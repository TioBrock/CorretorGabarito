"""FastAPI application for exams, classes, templates and reviewed scans."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
import asyncio
import base64
import csv
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import threading
import time
from tempfile import SpooledTemporaryFile
from typing import Any
from uuid import uuid4

import cv2
from fastapi import Depends, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps, UnidentifiedImageError
import numpy as np
import segno
from starlette.datastructures import UploadFile as StarletteUploadFile

from omr_api.batch import MAX_BATCH_BYTES, MAX_BATCH_ITEMS, expand_scan_sources, render_roster_batch, validate_roster
from omr_api.database import connect, initialize, resolve_database_url
from omr_api.schemas import ClassInput, ExamInput, PairingInput, ScanPatch
from psycopg import IntegrityError, OperationalError
from omr_core.detect import OMRError, rectify_page
from omr_core.layout import create_layout
from omr_core.read import read_array
from omr_core.render import render_pdf


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
THRESHOLDS_PATH = Path(__file__).resolve().parent.parent / "omr_core/config/thresholds_v1.json"


class ApiProblem(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: Any = None) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _scan_result(data: str) -> dict[str, Any]:
    return json.loads(data)


def _score(result: dict[str, Any], answer_key: list[str | None], weights: list[float], *, manual: bool, annulled_policy: str = "credit") -> dict[str, Any]:
    maximum = sum(weight for key, weight in zip(answer_key, weights, strict=True) if key is not None or annulled_policy == "credit")
    if not manual:
        return {"value": None, "max": maximum, "provisional": True}
    earned = 0.0
    for answer in result["answers"]:
        index = int(answer["question"]) - 1
        if answer_key[index] is None and annulled_policy == "credit":
            earned += weights[index]
        elif answer_key[index] is not None and answer.get("choice") == answer_key[index]:
            earned += weights[index]
    return {"value": earned, "max": maximum, "provisional": False}


def _student_payload(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "series": row["series"],
        "class_name": row["class_name"],
        "call_number": row["call_number"],
    }


def _decode_image(data: bytes) -> np.ndarray:
    try:
        with Image.open(BytesIO(data)) as source:
            if source.format not in {"JPEG", "PNG"}:
                raise ApiProblem(415, "invalid_file_type", "Envie uma imagem JPG ou PNG.")
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise ApiProblem(413, "image_too_large", "A imagem excede o limite de 40 megapixels.")
            corrected = ImageOps.exif_transpose(source).convert("RGB")
            return cv2.cvtColor(np.asarray(corrected), cv2.COLOR_RGB2BGR)
    except ApiProblem:
        raise
    except (OSError, UnidentifiedImageError) as exc:
        raise ApiProblem(415, "invalid_image", "O arquivo enviado não é uma imagem JPG ou PNG válida.") from exc


def _write_overlay(image: np.ndarray, layout: dict[str, Any], result: dict[str, Any], cfg: dict[str, Any], path: Path) -> None:
    rectified = rectify_page(image, layout, float(cfg["pixels_per_mm"])).image
    overlay = cv2.cvtColor(rectified, cv2.COLOR_GRAY2BGR)
    ppm = float(cfg["pixels_per_mm"])
    for answer in result["answers"]:
        question = layout["questions"][int(answer["question"]) - 1]
        for bubble in question["bubbles"]:
            x = round(float(bubble["cx_mm"]) * ppm)
            y = round(float(bubble["cy_mm"]) * ppm)
            radius = max(5, round(float(bubble["diameter_mm"]) * ppm / 2) + 2)
            if answer.get("choice") == bubble["choice"]:
                color = (30, 150, 40)
                thickness = 3
            elif answer["state"] in {"multipla", "duvidosa"} and bubble["choice"] in answer.get("candidates", []):
                color = (20, 140, 230)
                thickness = 3
            else:
                color = (150, 150, 150)
                thickness = 1
            cv2.circle(overlay, (x, y), radius, color, thickness, lineType=cv2.LINE_AA)
    ok, encoded = cv2.imencode(".png", overlay)
    if not ok:
        raise ApiProblem(500, "overlay_failed", "Não foi possível gravar a imagem de auditoria.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded.tobytes())


def _remove_orphan_overlays(database_url: str, overlay_dir: Path) -> None:
    if not overlay_dir.exists():
        return
    with connect(database_url) as connection:
        rows = connection.execute("SELECT overlay_path FROM scans WHERE overlay_path IS NOT NULL").fetchall()
    retained = {str(Path(row["overlay_path"]).resolve()) for row in rows}
    for path in overlay_dir.glob("*.png"):
        if str(path.resolve()) not in retained:
            path.unlink(missing_ok=True)


def _preflight_image(image: np.ndarray, layout: dict[str, Any]) -> dict[str, Any]:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    detector = cv2.aruco.ArucoDetector(
        cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), cv2.aruco.DetectorParameters()
    )
    _, ids, _ = detector.detectMarkers(gray)
    visible = sorted(int(value) for value in ids.flatten()) if ids is not None else []
    expected = sorted(int(marker["marker_id"]) for marker in layout["markers"])
    return {
        "markers": visible,
        "expected_markers": expected,
        "all_markers_visible": visible == expected,
        "laplacian_variance": round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2),
    }


def create_app(
    *,
    database_url: str | None = None,
    api_key: str | None = None,
    retention_days: int | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    db_url = resolve_database_url(database_url)
    key = api_key if api_key is not None else os.environ.get("OMR_API_KEY")
    retention = retention_days if retention_days is not None else int(os.environ.get("OMR_RETENTION_DAYS", "30"))
    if retention < 0:
        raise ValueError("OMR_RETENTION_DAYS não pode ser negativo.")
    initialize(db_url, retention)
    storage_dir = data_dir or Path(os.environ.get("OMR_DATA_DIR", "data"))
    overlay_dir = storage_dir / "overlays"
    jobs_dir = storage_dir / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    _remove_orphan_overlays(db_url, overlay_dir)
    with connect(db_url) as connection:
        interrupted = connection.execute("SELECT id FROM jobs WHERE status IN ('queued', 'running')").fetchall()
        for row in interrupted:
            connection.execute(
                "UPDATE jobs SET status = 'failed', report_json = %s, finished_at = %s WHERE id = %s",
                (_json([{"code": "server_restarted", "message": "O serviço reiniciou antes do lote terminar."}]), _now(), row["id"]),
            )
    app = FastAPI(title="CorretorGabarito API", version="0.1.0")
    app.state.database_url = db_url
    app.state.api_key = key
    app.state.retention_days = retention
    app.state.overlay_dir = overlay_dir
    app.state.jobs_dir = jobs_dir
    app.state.pairings = {}

    @app.exception_handler(ApiProblem)
    async def api_problem_handler(_: Request, exc: ApiProblem) -> JSONResponse:
        error: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.details is not None:
            error["details"] = exc.details
        return JSONResponse(status_code=exc.status_code, content={"error": error})

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {"field": ".".join(str(part) for part in item["loc"] if part not in {"body", "query", "path"}), "message": item["msg"]}
            for item in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "validation_error", "message": "Os dados enviados são inválidos.", "details": details}},
        )

    @app.exception_handler(OperationalError)
    async def database_unavailable_handler(_: Request, __: OperationalError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "database_unavailable", "message": "Banco de dados indisponível. Tente novamente em instantes."}},
        )

    async def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
        expected = app.state.api_key
        if not expected:
            raise ApiProblem(503, "api_key_not_configured", "Configure OMR_API_KEY antes de usar a API.")
        if x_api_key is None or not hmac.compare_digest(x_api_key, expected):
            raise ApiProblem(401, "invalid_api_key", "Chave de API ausente ou inválida.")

    def active_pairing(token: str) -> dict[str, Any]:
        now = time.time()
        for pairing_id, session in list(app.state.pairings.items()):
            if session["expires_at"] <= now:
                del app.state.pairings[pairing_id]
            elif secrets.compare_digest(session["token"], token):
                return {"id": pairing_id, **session}
        raise ApiProblem(410, "pairing_expired", "O pareamento expirou. Gere um QR novo no computador.")

    def exam_layout(exam: dict[str, Any]) -> dict[str, Any]:
        layout = create_layout(
            question_count=exam["question_count"], choice_count=exam["choice_count"], title=exam["title"]
        )
        layout_id = str(layout["layout_id"])
        layout["qr"]["payload"] = {"type": "template", "exam_id": exam["id"], "layout_id": layout_id}
        return layout

    def update_job(job_id: str, **fields: Any) -> None:
        allowed = {"status", "progress", "total", "report_json", "output_path", "finished_at"}
        values = {key: value for key, value in fields.items() if key in allowed}
        if not values:
            return
        assignments = ", ".join(f"{key} = %s" for key in values)
        with connect(app.state.database_url) as connection:
            connection.execute(f"UPDATE jobs SET {assignments} WHERE id = %s", (*values.values(), job_id))

    def start_job(job_id: str, target: Any) -> None:
        def run() -> None:
            update_job(job_id, status="running")
            try:
                target()
            except Exception as exc:
                with connect(app.state.database_url) as connection:
                    row = connection.execute("SELECT output_path FROM jobs WHERE id = %s", (job_id,)).fetchone()
                    connection.execute("DELETE FROM sheets WHERE job_id = %s", (job_id,))
                if row is not None and row["output_path"]:
                    Path(row["output_path"]).unlink(missing_ok=True)
                update_job(
                    job_id,
                    status="failed",
                    report_json=_json([{"code": "job_failed", "message": str(exc)}]),
                    finished_at=_now(),
                )

        threading.Thread(target=run, name=f"omr-job-{job_id[:8]}", daemon=True).start()

    web_root = Path(__file__).resolve().parent / "web"

    @app.get("/", include_in_schema=False)
    async def home() -> HTMLResponse:
        return HTMLResponse(
            content=(web_root / "index.html").read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"},
        )

    app.mount("/web", StaticFiles(directory=web_root, html=True), name="web")

    @app.get("/v1/health")
    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "corretor-gabarito"}

    @app.post("/v1/classes", status_code=201, dependencies=[Depends(require_api_key)])
    async def create_class(payload: ClassInput) -> dict[str, Any]:
        class_id = str(uuid4())
        try:
            with connect(app.state.database_url) as connection:
                connection.execute(
                    "INSERT INTO classes(id, name, created_at) VALUES (%s, %s, %s)", (class_id, payload.name, _now())
                )
                for student in payload.students:
                    connection.execute(
                        "INSERT INTO students(id, class_id, name, series, call_number, registration) VALUES (%s, %s, %s, %s, %s, %s)",
                        (str(uuid4()), class_id, student.name, student.series or payload.series or payload.name, student.call_number, student.registration),
                    )
        except IntegrityError as exc:
            raise ApiProblem(409, "duplicate_call_number", "A turma contém números de chamada duplicados.") from exc
        return {"id": class_id, "name": payload.name, "student_count": len(payload.students)}

    @app.get("/v1/classes", dependencies=[Depends(require_api_key)])
    async def list_classes() -> list[dict[str, Any]]:
        with connect(app.state.database_url) as connection:
            rows = connection.execute(
                "SELECT c.id, c.name, c.created_at, COUNT(s.id) AS student_count "
                "FROM classes c LEFT JOIN students s ON s.class_id = c.id GROUP BY c.id ORDER BY c.created_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    @app.get("/v1/classes/{class_id}/students", dependencies=[Depends(require_api_key)])
    async def list_students(class_id: str) -> list[dict[str, Any]]:
        with connect(app.state.database_url) as connection:
            class_row = connection.execute("SELECT id FROM classes WHERE id = %s", (class_id,)).fetchone()
            if class_row is None:
                raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
            rows = connection.execute(
                "SELECT id, name, series, call_number, registration FROM students "
                "WHERE class_id = %s ORDER BY call_number",
                (class_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    @app.get("/v1/classes/{class_id}", dependencies=[Depends(require_api_key)])
    async def get_class(class_id: str) -> dict[str, Any]:
        with connect(app.state.database_url) as connection:
            class_row = connection.execute("SELECT id, name FROM classes WHERE id = %s", (class_id,)).fetchone()
            if class_row is None:
                raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
            rows = connection.execute("SELECT name, series, call_number, registration FROM students WHERE class_id = %s ORDER BY call_number", (class_id,)).fetchall()
        return {"id": class_row["id"], "name": class_row["name"], "students": [dict(row) for row in rows]}

    @app.put("/v1/classes/{class_id}", dependencies=[Depends(require_api_key)])
    async def update_class(class_id: str, payload: ClassInput) -> dict[str, Any]:
        try:
            with connect(app.state.database_url) as connection:
                if connection.execute("SELECT 1 FROM classes WHERE id = %s", (class_id,)).fetchone() is None:
                    raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
                existing = {row["call_number"]: row["id"] for row in connection.execute("SELECT id, call_number FROM students WHERE class_id = %s", (class_id,)).fetchall()}
                incoming_numbers = {student.call_number for student in payload.students}
                for number, student_id in existing.items():
                    if number not in incoming_numbers:
                        connection.execute("DELETE FROM students WHERE id = %s", (student_id,))
                connection.execute("UPDATE classes SET name = %s WHERE id = %s", (payload.name, class_id))
                for student in payload.students:
                    student_id = existing.get(student.call_number)
                    if student_id:
                        connection.execute("UPDATE students SET name = %s, series = %s, registration = %s WHERE id = %s", (student.name, student.series or payload.series or payload.name, student.registration, student_id))
                    else:
                        connection.execute("INSERT INTO students(id, class_id, name, series, call_number, registration) VALUES (%s, %s, %s, %s, %s, %s)", (str(uuid4()), class_id, student.name, student.series or payload.series or payload.name, student.call_number, student.registration))
        except IntegrityError as exc:
            raise ApiProblem(409, "duplicate_call_number", "A turma contém números de chamada duplicados.") from exc
        return {"id": class_id, "name": payload.name, "student_count": len(payload.students)}

    @app.delete("/v1/classes/{class_id}", status_code=204, dependencies=[Depends(require_api_key)])
    async def delete_class(class_id: str) -> Response:
        with connect(app.state.database_url) as connection:
            overlays = connection.execute(
                "SELECT overlay_path FROM scans WHERE class_id = %s AND overlay_path IS NOT NULL", (class_id,)
            ).fetchall()
            cursor = connection.execute("DELETE FROM classes WHERE id = %s", (class_id,))
        if cursor.rowcount == 0:
            raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
        for overlay in overlays:
            Path(overlay["overlay_path"]).unlink(missing_ok=True)
        return Response(status_code=204)

    @app.post("/v1/exams", status_code=201, dependencies=[Depends(require_api_key)])
    async def create_exam(payload: ExamInput) -> dict[str, Any]:
        exam_id = str(uuid4())
        with connect(app.state.database_url) as connection:
            connection.execute(
                "INSERT INTO exams(id, title, question_count, choice_count, answer_key_json, weights_json, annulled_policy, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (exam_id, payload.title, payload.questions, payload.choices, _json(payload.answer_key), _json(payload.weights), payload.annulled_policy, _now()),
            )
        return {
            "id": exam_id,
            "title": payload.title,
            "questions": payload.questions,
            "choices": payload.choices,
            "layout_id": f"omr-a4-v3-q{payload.questions}-c{payload.choices}",
        }

    @app.get("/v1/exams", dependencies=[Depends(require_api_key)])
    async def list_exams() -> list[dict[str, Any]]:
        with connect(app.state.database_url) as connection:
            rows = connection.execute(
                "SELECT id, title, question_count AS questions, choice_count AS choices, created_at FROM exams ORDER BY created_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    @app.get("/v1/exams/{exam_id}", dependencies=[Depends(require_api_key)])
    async def get_exam(exam_id: str) -> dict[str, Any]:
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT * FROM exams WHERE id = %s", (exam_id,)).fetchone()
        if exam is None:
            raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
        return {"id": exam["id"], "title": exam["title"], "questions": exam["question_count"], "choices": exam["choice_count"], "answer_key": json.loads(exam["answer_key_json"]), "weights": json.loads(exam["weights_json"]), "annulled_policy": exam["annulled_policy"]}

    @app.put("/v1/exams/{exam_id}", dependencies=[Depends(require_api_key)])
    async def update_exam(exam_id: str, payload: ExamInput) -> dict[str, Any]:
        with connect(app.state.database_url) as connection:
            cursor = connection.execute("UPDATE exams SET title = %s, question_count = %s, choice_count = %s, answer_key_json = %s, weights_json = %s, annulled_policy = %s WHERE id = %s", (payload.title, payload.questions, payload.choices, _json(payload.answer_key), _json(payload.weights), payload.annulled_policy, exam_id))
            scans = connection.execute("SELECT id, result_json FROM scans WHERE exam_id = %s", (exam_id,)).fetchall() if cursor.rowcount else []
        if cursor.rowcount == 0:
            raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
        for scan in scans:
            result = _scan_result(scan["result_json"])
            if result.get("status") == "reviewed" and len(result.get("answers", [])) == payload.questions:
                result["score"] = _score(result, payload.answer_key, payload.weights or [], manual=True, annulled_policy=payload.annulled_policy)
                with connect(app.state.database_url) as connection:
                    connection.execute("UPDATE scans SET result_json = %s WHERE id = %s", (_json(result), scan["id"]))
        return {"id": exam_id, "title": payload.title, "questions": payload.questions, "choices": payload.choices}

    @app.delete("/v1/exams/{exam_id}", status_code=204, dependencies=[Depends(require_api_key)])
    async def delete_exam(exam_id: str) -> Response:
        with connect(app.state.database_url) as connection:
            overlays = connection.execute("SELECT overlay_path FROM scans WHERE exam_id = %s AND overlay_path IS NOT NULL", (exam_id,)).fetchall()
            cursor = connection.execute("DELETE FROM exams WHERE id = %s", (exam_id,))
        if cursor.rowcount == 0:
            raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
        for overlay in overlays:
            Path(overlay["overlay_path"]).unlink(missing_ok=True)
        return Response(status_code=204)

    @app.get("/v1/exams/{exam_id}/template", dependencies=[Depends(require_api_key)])
    async def get_template(exam_id: str, format: str = "pdf", print_size: str = "A4", copies_per_a4: int = 1) -> Response:
        if format not in {"pdf", "png"}:
            raise ApiProblem(422, "invalid_format", "O formato deve ser pdf ou png.")
        if print_size not in {"A4", "A5", "A6", "A7"}:
            raise ApiProblem(422, "invalid_print_size", "O tamanho deve ser A4, A5, A6 ou A7.")
        if copies_per_a4 not in {1, 2, 4, 6, 8, 12}:
            raise ApiProblem(422, "invalid_copy_count", "Use 1, 2, 4, 6, 8 ou 12 cópias por A4.")
        if copies_per_a4 > 1 and (print_size != "A4" or format != "pdf"):
            raise ApiProblem(422, "invalid_copy_profile", "A repetição por folha exige PDF em tamanho A4.")
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT * FROM exams WHERE id = %s", (exam_id,)).fetchone()
        if exam is None:
            raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
        layout = exam_layout(exam)
        import tempfile

        with tempfile.TemporaryDirectory(prefix="omr-template-") as directory:
            pdf_path = Path(directory) / "template.pdf"
            render_pdf(layout, pdf_path, print_size=print_size, copies_per_a4=copies_per_a4)
            pdf_bytes = pdf_path.read_bytes()
            if format == "pdf":
                download_name = f"template-{exam_id}-{copies_per_a4}up.pdf" if copies_per_a4 > 1 else f"template-{exam_id}-{print_size}.pdf"
                return Response(
                    content=pdf_bytes,
                    media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{download_name}"'},
                )
            import pypdfium2 as pdfium

            document = pdfium.PdfDocument(str(pdf_path))
            bitmap = document[0].render(scale=300 / 72).to_pil().convert("RGB")
            image_buffer = BytesIO()
            bitmap.save(image_buffer, format="PNG", dpi=(300, 300))
            document.close()
            return Response(content=image_buffer.getvalue(), media_type="image/png")

    @app.post("/v1/exams/{exam_id}/sheets/batch", status_code=202, dependencies=[Depends(require_api_key)])
    async def create_sheet_batch(
        exam_id: str,
        file: UploadFile | None = File(default=None),
        class_id: str | None = Form(default=None),
        output_format: str = Form(default="pdf"),
        copies_per_a4: int = Form(default=1),
    ) -> dict[str, Any]:
        if output_format not in {"pdf", "pdf_zip", "png_zip"}:
            raise ApiProblem(422, "invalid_batch_format", "Use pdf, pdf_zip ou png_zip.")
        if copies_per_a4 not in {1, 2, 4, 8, 12}:
            raise ApiProblem(422, "invalid_copy_count", "Use 1, 2, 4, 8 ou 12 folhas por A4.")
        if output_format != "pdf" and copies_per_a4 != 1:
            raise ApiProblem(422, "invalid_copy_profile", "A disposição de várias folhas por A4 está disponível no PDF único.")
        if (file is None) == (class_id is None):
            raise ApiProblem(422, "batch_source_required", "Escolha uma turma cadastrada ou envie uma planilha.")
        if file is not None:
            data = await file.read(20 * 1024 * 1024 + 1)
            if len(data) > 20 * 1024 * 1024:
                raise ApiProblem(413, "roster_too_large", "A planilha excede 20 MB.")
            try:
                parsed = validate_roster(data, file.filename or "lista.csv")
            except ValueError as exc:
                raise ApiProblem(422, "invalid_roster", str(exc)) from exc
        else:
            with connect(app.state.database_url) as connection:
                class_row = connection.execute("SELECT id, name FROM classes WHERE id = %s", (class_id,)).fetchone()
                if class_row is None:
                    raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
                students = connection.execute(
                    "SELECT id, name, series, call_number, registration FROM students WHERE class_id = %s ORDER BY call_number",
                    (class_id,),
                ).fetchall()
            parsed = {
                "total_rows": len(students),
                "errors": [],
                "valid": [
                    {"row": index, "name": student["name"], "series": student["series"], "class_name": class_row["name"], "call_number": student["call_number"], "registration": student["registration"], "student_id": student["id"]}
                    for index, student in enumerate(students, start=1)
                ],
            }
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT * FROM exams WHERE id = %s", (exam_id,)).fetchone()
            if exam is None:
                raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
            job_id = str(uuid4())
            now = _now()
            output_dir = app.state.jobs_dir / job_id
            output_dir.mkdir(parents=True, exist_ok=True)
            suffix = ".pdf" if output_format == "pdf" else ".zip"
            output_path = output_dir / f"gabaritos{suffix}"
            errors = list(parsed["errors"])
            matched_rows = []
            for row in parsed["valid"]:
                matches = connection.execute(
                    "SELECT c.id AS class_id, s.id AS student_id, s.name FROM classes c "
                    "JOIN students s ON s.class_id = c.id WHERE lower(c.name) = lower(%s) "
                    "AND lower(s.series) = lower(%s) AND s.call_number = %s",
                    (row["class_name"], row["series"], row["call_number"]),
                ).fetchall()
                if not matches:
                    errors.append({"row": row["row"], "code": "student_not_found", "message": "Turma, série e chamada não correspondem a um aluno cadastrado."})
                    continue
                matching_names = [match for match in matches if match["name"].casefold() == row["name"].casefold()]
                if len(matching_names) != 1:
                    message = "O nome não confere com o cadastro." if not matching_names else "A linha corresponde a mais de uma turma cadastrada."
                    errors.append({"row": row["row"], "code": "roster_mismatch", "message": message})
                    continue
                student = matching_names[0]
                existing_sheet = connection.execute(
                    "SELECT id FROM sheets WHERE exam_id = %s AND student_id = %s", (exam_id, student["student_id"])
                ).fetchone()
                if existing_sheet:
                    errors.append({"row": row["row"], "code": "duplicate_sheet", "message": "Já existe uma folha individual desta avaliação para o aluno."})
                    continue
                matched_rows.append({**row, "class_id": student["class_id"], "student_id": student["student_id"], "sheet_id": str(uuid4())})

            job_report = errors + [
                {
                    "row": row["row"],
                    "state": "queued",
                    "sheet_id": row["sheet_id"],
                    "name": row["name"],
                    "call_number": row["call_number"],
                }
                for row in matched_rows
            ]
            connection.execute(
                "INSERT INTO jobs(id, kind, status, progress, total, report_json, output_path, created_at) "
                "VALUES (%s, 'sheet_batch', 'queued', 0, %s, %s, %s, %s)",
                (job_id, len(matched_rows), _json(job_report), str(output_path), now),
            )
            for row in matched_rows:
                connection.execute(
                    "INSERT INTO sheets(id, exam_id, class_id, student_id, layout_id, job_id, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (row["sheet_id"], exam_id, row["class_id"], row["student_id"], f"omr-a4-v3-q{exam['question_count']}-c{exam['choice_count']}", job_id, now),
                )

        def render_job() -> None:
            job_output = output_path
            if matched_rows:
                render_roster_batch(
                    matched_rows,
                    output_path=job_output,
                    output_format=output_format,
                    exam_id=exam_id,
                    exam_title=exam["title"],
                    questions=exam["question_count"],
                    choices=exam["choice_count"],
                    copies_per_a4=copies_per_a4,
                    report=job_report,
                    on_progress=lambda progress: update_job(job_id, progress=progress, total=len(matched_rows)),
                )
            elif output_format == "pdf":
                job_output = output_path.with_suffix(".json")
                job_output.write_text(json.dumps({"items": job_report}, ensure_ascii=False, indent=2), encoding="utf-8")
            for item in job_report:
                if item.get("state") == "queued":
                    item["state"] = "generated"
            update_job(job_id, status="complete", progress=len(matched_rows), total=len(matched_rows), report_json=_json(job_report), output_path=str(job_output), finished_at=_now())

        start_job(job_id, render_job)
        return {"job_id": job_id, "status": "queued", "rows": parsed["total_rows"], "valid_rows": len(matched_rows), "error_count": len(errors)}

    @app.post("/v1/preflight", dependencies=[Depends(require_api_key)])
    async def desktop_preflight(exam_id: str = Form(...), file: UploadFile = File(...)) -> dict[str, Any]:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise ApiProblem(413, "file_too_large", "A captura excede o limite de 20 MB.")
        image = _decode_image(data)
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT * FROM exams WHERE id = %s", (exam_id,)).fetchone()
        if exam is None:
            raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
        return _preflight_image(image, exam_layout(exam))

    @app.post("/v1/pairings", dependencies=[Depends(require_api_key)])
    async def create_pairing(payload: PairingInput) -> dict[str, Any]:
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT id FROM exams WHERE id = %s", (payload.exam_id,)).fetchone()
            class_row = connection.execute("SELECT id FROM classes WHERE id = %s", (payload.class_id,)).fetchone()
        if exam is None:
            raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
        if class_row is None:
            raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
        pairing_id = str(uuid4())
        token = secrets.token_urlsafe(32)
        expires_at = time.time() + 600
        join_url = f"{payload.base_url}/?pair_token={token}"
        qr_buffer = BytesIO()
        segno.make(join_url, error="M").save(qr_buffer, kind="png", scale=6, border=4)
        app.state.pairings[pairing_id] = {
            "token": token,
            "exam_id": payload.exam_id,
            "class_id": payload.class_id,
            "expires_at": expires_at,
            "scans": [],
        }
        return {
            "id": pairing_id,
            "join_url": join_url,
            "qr_data_url": "data:image/png;base64," + base64.b64encode(qr_buffer.getvalue()).decode("ascii"),
            "expires_in_seconds": 600,
        }

    @app.get("/v1/pairings/{pairing_id}", dependencies=[Depends(require_api_key)])
    async def get_pairing(pairing_id: str) -> dict[str, Any]:
        session = app.state.pairings.get(pairing_id)
        if session is None or session["expires_at"] <= time.time():
            app.state.pairings.pop(pairing_id, None)
            raise ApiProblem(410, "pairing_expired", "O pareamento expirou. Gere um QR novo no computador.")
        with connect(app.state.database_url) as connection:
            records = [
                connection.execute("SELECT result_json, created_at, overlay_path FROM scans WHERE id = %s", (scan_id,)).fetchone()
                for scan_id in session["scans"]
            ]
        scans = []
        for scan_id, row in zip(session["scans"], records, strict=True):
            if row is not None:
                scans.append({"id": scan_id, **_scan_result(row["result_json"]), "created_at": row["created_at"], "overlay_url": f"/v1/scans/{scan_id}/overlay"})
        return {"id": pairing_id, "expires_in_seconds": max(0, int(session["expires_at"] - time.time())), "scans": scans}

    @app.post("/v1/pairings/join/{token}/preflight")
    async def pairing_preflight(token: str, file: UploadFile = File(...)) -> dict[str, Any]:
        session = active_pairing(token)
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise ApiProblem(413, "file_too_large", "A captura excede o limite de 20 MB.")
        image = _decode_image(data)
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT * FROM exams WHERE id = %s", (session["exam_id"],)).fetchone()
        if exam is None:
            raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
        return _preflight_image(image, exam_layout(exam))

    @app.post("/v1/pairings/join/{token}/scans", status_code=201)
    async def pairing_scan(token: str, file: UploadFile = File(...)) -> dict[str, Any]:
        session = active_pairing(token)
        result = await create_scan(exam_id=session["exam_id"], class_id=session["class_id"], file=file, files=[])
        session["scans"].append(result["id"])
        return result

    @app.post("/v1/scans", status_code=201, dependencies=[Depends(require_api_key)])
    async def create_scan(
        exam_id: str = Form(...),
        class_id: str = Form(...),
        file: UploadFile | None = File(default=None),
        files: list[UploadFile] | None = File(default=None),
    ) -> Any:
        incoming = list(files or [])
        if file is not None:
            incoming.insert(0, file)
        if not incoming:
            raise ApiProblem(422, "missing_files", "Envie uma imagem, PDF ou ZIP.")
        if len(incoming) > 1 or Path(incoming[0].filename or "").suffix.lower() in {".pdf", ".zip"}:
            queued = await create_scan_batch(exam_id=exam_id, class_id=class_id, files=incoming)
            return JSONResponse(status_code=202, content=queued)
        file = incoming[0]
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise ApiProblem(413, "file_too_large", "O arquivo excede o limite de 20 MB.")
        image = _decode_image(data)
        file_hash = sha256(data).hexdigest()
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT * FROM exams WHERE id = %s", (exam_id,)).fetchone()
            if exam is None:
                raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
            class_row = connection.execute("SELECT * FROM classes WHERE id = %s", (class_id,)).fetchone()
            if class_row is None:
                raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
            duplicate = connection.execute(
                "SELECT id FROM scans WHERE exam_id = %s AND class_id = %s AND sha256 = %s", (exam_id, class_id, file_hash)
            ).fetchone()
            if duplicate:
                raise ApiProblem(409, "duplicate_scan", "Esta imagem já foi enviada para a avaliação e turma selecionadas.")

            layout = exam_layout(exam)
            thresholds = json.loads(THRESHOLDS_PATH.read_text(encoding="utf-8"))
            try:
                result = read_array(image, layout, thresholds)
            except OMRError as exc:
                raise ApiProblem(422, exc.code, exc.message) from exc

            qr_payload = result.get("qr", {}).get("payload") or {}
            qr_exam = qr_payload.get("exam_id")
            qr_layout = qr_payload.get("layout_id")
            if qr_exam is not None and qr_exam != exam_id:
                raise ApiProblem(422, "qr_exam_mismatch", "O QR desta folha pertence a outra avaliação.")
            if qr_layout is not None and qr_layout != layout["layout_id"]:
                raise ApiProblem(422, "qr_layout_mismatch", "O QR indica um modelo de folha diferente.")
            result["model_confirmed"] = qr_exam == exam_id and qr_layout == layout["layout_id"]
            if not result["model_confirmed"] and "model_unconfirmed" not in result["review_reasons"]:
                result["review_reasons"].append("model_unconfirmed")
                result["status"] = "needs_review"

            sheet_id = qr_payload.get("sheet_id")
            sheet_row = None
            if sheet_id is not None:
                sheet_row = connection.execute(
                    "SELECT sh.id, sh.exam_id, sh.class_id, sh.student_id, s.call_number "
                    "FROM sheets sh JOIN students s ON s.id = sh.student_id WHERE sh.id = %s",
                    (sheet_id,),
                ).fetchone()
                if sheet_row is None:
                    raise ApiProblem(422, "unknown_sheet_id", "O QR não corresponde a uma folha de lote conhecida.")
                if sheet_row["exam_id"] != exam_id or sheet_row["class_id"] != class_id:
                    raise ApiProblem(422, "qr_sheet_mismatch", "O QR indica outra avaliação ou turma.")
                if result["attendance"]["value"] is not None and result["attendance"]["value"] != sheet_row["call_number"]:
                    result["review_reasons"].append("qr_attendance_mismatch")
                    result["status"] = "needs_review"

            student_row = None
            qr_attendance_mismatch = "qr_attendance_mismatch" in result["review_reasons"]
            if result["attendance"]["value"] is not None and not qr_attendance_mismatch:
                student_row = connection.execute(
                    "SELECT s.*, c.name AS class_name FROM students s JOIN classes c ON c.id = s.class_id "
                    "WHERE s.class_id = %s AND s.call_number = %s",
                    (class_id, result["attendance"]["value"]),
                ).fetchone()
            if student_row is None:
                result["review_reasons"].append("student_not_found")
                result["status"] = "needs_review"
            else:
                duplicate_student = connection.execute(
                    "SELECT id FROM scans WHERE exam_id = %s AND class_id = %s AND student_id = %s",
                    (exam_id, class_id, student_row["id"]),
                ).fetchone()
                if duplicate_student:
                    raise ApiProblem(
                        409,
                        "duplicate_sheet",
                        "Já existe uma folha enviada para este aluno nesta avaliação. Apague a anterior antes de reenviar.",
                        {"scan_id": duplicate_student["id"]},
                    )
            student = _student_payload(student_row)
            weights = json.loads(exam["weights_json"])
            answer_key = json.loads(exam["answer_key_json"])
            result["student"] = student
            result["score"] = _score(result, answer_key, weights, manual=False, annulled_policy=exam["annulled_policy"])
            scan_id = str(uuid4())
            now = _now()
            overlay_path = (app.state.overlay_dir / f"{scan_id}.png").resolve()
            _write_overlay(image, layout, result, thresholds, overlay_path)
            result["overlay_url"] = f"/v1/scans/{scan_id}/overlay"
            connection.execute(
                "INSERT INTO scans(id, exam_id, class_id, student_id, sheet_id, sha256, overlay_path, original_result_json, result_json, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (scan_id, exam_id, class_id, student["id"] if student else None, sheet_row["id"] if sheet_row else None, file_hash, str(overlay_path), _json(result), _json(result), now),
            )
        result.update({"id": scan_id, "created_at": now})
        return result

    @app.get("/v1/scans/{scan_id}", dependencies=[Depends(require_api_key)])
    async def get_scan(scan_id: str) -> dict[str, Any]:
        with connect(app.state.database_url) as connection:
            row = connection.execute("SELECT result_json, created_at, overlay_path FROM scans WHERE id = %s", (scan_id,)).fetchone()
        if row is None:
            raise ApiProblem(404, "scan_not_found", "Leitura não encontrada.")
        return {
            "id": scan_id,
            **_scan_result(row["result_json"]),
            "created_at": row["created_at"],
            "overlay_url": f"/v1/scans/{scan_id}/overlay" if row["overlay_path"] else None,
        }

    @app.get("/v1/scans/{scan_id}/overlay", dependencies=[Depends(require_api_key)])
    async def get_overlay(scan_id: str) -> Response:
        with connect(app.state.database_url) as connection:
            row = connection.execute("SELECT overlay_path FROM scans WHERE id = %s", (scan_id,)).fetchone()
        if row is None:
            raise ApiProblem(404, "scan_not_found", "Leitura não encontrada.")
        path = Path(row["overlay_path"]) if row["overlay_path"] else None
        if path is None or not path.is_file():
            raise ApiProblem(404, "overlay_not_found", "A imagem de auditoria não está disponível.")
        return Response(content=path.read_bytes(), media_type="image/png")

    @app.patch("/v1/scans/{scan_id}", dependencies=[Depends(require_api_key)])
    async def review_scan(scan_id: str, patch: ScanPatch) -> dict[str, Any]:
        with connect(app.state.database_url) as connection:
            scan = connection.execute("SELECT * FROM scans WHERE id = %s", (scan_id,)).fetchone()
            if scan is None:
                raise ApiProblem(404, "scan_not_found", "Leitura não encontrada.")
            exam = connection.execute("SELECT * FROM exams WHERE id = %s", (scan["exam_id"],)).fetchone()
            result = _scan_result(scan["result_json"])
            if patch.student_id is not None:
                student = connection.execute(
                    "SELECT s.*, c.name AS class_name FROM students s JOIN classes c ON c.id = s.class_id "
                    "WHERE s.id = %s AND s.class_id = %s",
                    (patch.student_id, scan["class_id"]),
                ).fetchone()
                if student is None:
                    raise ApiProblem(422, "invalid_student", "O aluno selecionado não pertence à turma desta leitura.")
                duplicate_student = connection.execute(
                    "SELECT id FROM scans WHERE exam_id = %s AND class_id = %s AND student_id = %s AND id != %s",
                    (scan["exam_id"], scan["class_id"], patch.student_id, scan_id),
                ).fetchone()
                if duplicate_student:
                    raise ApiProblem(409, "duplicate_sheet", "Já existe uma folha deste aluno nesta avaliação.", {"scan_id": duplicate_student["id"]})
                result["student"] = _student_payload(student)
            result["model_confirmed"] = bool(result.get("model_confirmed") or patch.model_confirmed)
            if patch.answers is not None:
                answer_by_number = {int(answer["question"]): answer for answer in result["answers"]}
                for question_number, choice in patch.answers.items():
                    if question_number not in answer_by_number:
                        raise ApiProblem(422, "invalid_question", "A questão informada não existe nesta avaliação.")
                    if choice is not None and choice != "MULTIPLE" and choice not in {chr(ord("A") + index) for index in range(exam["choice_count"])}:
                        raise ApiProblem(422, "invalid_choice", "A alternativa informada não existe nesta avaliação.")
                    answer = answer_by_number[question_number]
                    if choice == "MULTIPLE":
                        answer["state"] = "multipla"
                        answer["choice"] = None
                        answer["candidates"] = answer.get("candidates") or []
                    else:
                        answer["state"] = "manual_marked" if choice is not None else "branco"
                        answer["choice"] = choice
                        answer["candidates"] = [choice] if choice is not None else []
            reasons = []
            if result.get("student") is None:
                reasons.append("student_not_found")
            if not result["model_confirmed"]:
                reasons.append("model_unconfirmed")
            if any(answer["state"] in {"multipla", "duvidosa"} for answer in result["answers"]) and not patch.complete_with_ambiguous:
                reasons.append("ambiguous_mark")
            all_questions = {int(answer["question"]) for answer in result["answers"]}
            if patch.answers is None or set(patch.answers) != all_questions:
                reasons.append("manual_answers_incomplete")
            if reasons:
                result["status"] = "needs_review"
                result["review_reasons"] = reasons
                manual = False
            else:
                result["status"] = "reviewed"
                result["review_reasons"] = []
                manual = True
            result["score"] = _score(result, json.loads(exam["answer_key_json"]), json.loads(exam["weights_json"]), manual=manual, annulled_policy=exam["annulled_policy"])
            result["review_completed_with_ambiguous"] = bool(manual and patch.complete_with_ambiguous)
            now = _now()
            connection.execute(
                "UPDATE scans SET student_id = %s, result_json = %s, reviewed_at = %s WHERE id = %s",
                (result["student"]["id"] if result.get("student") else None, _json(result), now if manual else None, scan_id),
            )
        return {"id": scan_id, **result}

    @app.delete("/v1/scans/{scan_id}", status_code=204, dependencies=[Depends(require_api_key)])
    async def delete_scan(scan_id: str) -> Response:
        with connect(app.state.database_url) as connection:
            row = connection.execute("SELECT overlay_path FROM scans WHERE id = %s", (scan_id,)).fetchone()
            if row is None:
                raise ApiProblem(404, "scan_not_found", "Leitura não encontrada.")
            cursor = connection.execute("DELETE FROM scans WHERE id = %s", (scan_id,))
        if cursor.rowcount == 0:
            raise ApiProblem(404, "scan_not_found", "Leitura não encontrada.")
        if row["overlay_path"]:
            Path(row["overlay_path"]).unlink(missing_ok=True)
        return Response(status_code=204)

    @app.post("/v1/scans/batch", status_code=202, dependencies=[Depends(require_api_key)])
    async def create_scan_batch(
        exam_id: str = Form(...),
        class_id: str = Form(...),
        files: list[UploadFile] = File(...),
    ) -> dict[str, Any]:
        if not files or len(files) > MAX_BATCH_ITEMS:
            raise ApiProblem(413, "batch_file_count", f"Envie entre 1 e {MAX_BATCH_ITEMS} arquivos.")
        with connect(app.state.database_url) as connection:
            if connection.execute("SELECT 1 FROM exams WHERE id = %s", (exam_id,)).fetchone() is None:
                raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
            if connection.execute("SELECT 1 FROM classes WHERE id = %s", (class_id,)).fetchone() is None:
                raise ApiProblem(404, "class_not_found", "Turma não encontrada.")
        sources = []
        total_bytes = 0
        for upload in files:
            data = await upload.read(MAX_BATCH_BYTES + 1)
            total_bytes += len(data)
            if total_bytes > MAX_BATCH_BYTES:
                raise ApiProblem(413, "batch_too_large", "O envio excede 100 MB no total.")
            sources.append((Path(upload.filename or "arquivo").name, data))

        job_id = str(uuid4())
        created_at = _now()
        output_dir = app.state.jobs_dir / job_id
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / "relatorio.json"
        with connect(app.state.database_url) as connection:
            connection.execute(
                "INSERT INTO jobs(id, kind, status, progress, total, report_json, output_path, created_at) "
                "VALUES (%s, 'scan_batch', 'queued', 0, 0, '[]', %s, %s)",
                (job_id, str(output_path), created_at),
            )

        def process_job() -> None:
            pages, report = expand_scan_sources(sources)
            total = len(pages) + len(report)
            update_job(job_id, total=total, report_json=_json(report))
            for index, page in enumerate(pages, start=1):
                try:
                    upload_buffer = SpooledTemporaryFile(max_size=len(page["data"]) + 1)
                    try:
                        upload_buffer.write(page["data"])
                        upload_buffer.seek(0)
                        upload = StarletteUploadFile(file=upload_buffer, filename=Path(page["file"]).name)
                        result = asyncio.run(create_scan(exam_id=exam_id, class_id=class_id, file=upload, files=[]))
                    finally:
                        upload_buffer.close()
                    report.append(
                        {
                            "file": page["file"],
                            "page": page["page"],
                            "state": "review" if result["status"] == "needs_review" else "corrected",
                            "scan_id": result["id"],
                            "student": result.get("student"),
                            "status": result["status"],
                        }
                    )
                except ApiProblem as exc:
                    report.append(
                        {
                            "file": page["file"],
                            "page": page["page"],
                            "state": "rejected",
                            "code": exc.code,
                            "message": exc.message,
                        }
                    )
                except Exception as exc:
                    report.append(
                        {
                            "file": page["file"],
                            "page": page["page"],
                            "state": "rejected",
                            "code": "scan_failed",
                            "message": str(exc),
                        }
                    )
                update_job(job_id, progress=len(report), total=total, report_json=_json(report))
            output_path.write_text(json.dumps({"items": report}, ensure_ascii=False, indent=2), encoding="utf-8")
            update_job(job_id, status="complete", progress=total, total=total, report_json=_json(report), output_path=str(output_path), finished_at=_now())

        start_job(job_id, process_job)
        return {"job_id": job_id, "status": "queued", "file_count": len(sources)}

    @app.get("/v1/jobs/{job_id}", dependencies=[Depends(require_api_key)])
    async def get_job(job_id: str) -> dict[str, Any]:
        with connect(app.state.database_url) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()
        if row is None:
            raise ApiProblem(404, "job_not_found", "Lote não encontrado.")
        output_path = Path(row["output_path"]) if row["output_path"] else None
        return {
            "id": row["id"],
            "kind": row["kind"],
            "status": row["status"],
            "progress": row["progress"],
            "total": row["total"],
            "report": json.loads(row["report_json"]),
            "download_available": bool(output_path and output_path.is_file()),
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
        }

    @app.get("/v1/jobs/{job_id}/download", dependencies=[Depends(require_api_key)])
    async def download_job(job_id: str) -> Response:
        with connect(app.state.database_url) as connection:
            row = connection.execute("SELECT output_path FROM jobs WHERE id = %s", (job_id,)).fetchone()
        if row is None:
            raise ApiProblem(404, "job_not_found", "Lote não encontrado.")
        path = Path(row["output_path"]) if row["output_path"] else None
        if path is None or not path.is_file():
            raise ApiProblem(409, "job_not_ready", "O arquivo ainda não está pronto para baixar.")
        media_type = "application/pdf" if path.suffix.lower() == ".pdf" else "application/zip" if path.suffix.lower() == ".zip" else "application/json"
        return Response(content=path.read_bytes(), media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{path.name}"'})

    @app.delete("/v1/jobs/{job_id}", status_code=204, dependencies=[Depends(require_api_key)])
    async def delete_job(job_id: str) -> Response:
        with connect(app.state.database_url) as connection:
            row = connection.execute("SELECT output_path FROM jobs WHERE id = %s", (job_id,)).fetchone()
            if row is None:
                raise ApiProblem(404, "job_not_found", "Lote não encontrado.")
            connection.execute("DELETE FROM sheets WHERE job_id = %s", (job_id,))
            connection.execute("DELETE FROM jobs WHERE id = %s", (job_id,))
        if row["output_path"]:
            path = Path(row["output_path"])
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        return Response(status_code=204)

    @app.get("/v1/exams/{exam_id}/results", dependencies=[Depends(require_api_key)])
    async def export_results(exam_id: str, format: str = "json") -> Response:
        if format not in {"json", "csv", "pdf"}:
            raise ApiProblem(422, "invalid_format", "O formato deve ser json, csv ou pdf.")
        with connect(app.state.database_url) as connection:
            exam = connection.execute("SELECT title, question_count, answer_key_json FROM exams WHERE id = %s", (exam_id,)).fetchone()
            if exam is None:
                raise ApiProblem(404, "exam_not_found", "Avaliação não encontrada.")
            rows = connection.execute(
                "SELECT sc.id, sc.result_json, sc.created_at, s.name, s.series, c.name AS class_name, s.call_number "
                "FROM scans sc LEFT JOIN students s ON s.id = sc.student_id "
                "LEFT JOIN classes c ON c.id = sc.class_id WHERE sc.exam_id = %s ORDER BY c.name, s.call_number, sc.created_at",
                (exam_id,),
            ).fetchall()
        results = []
        for row in rows:
            result = _scan_result(row["result_json"])
            results.append(
                {
                    "scan_id": row["id"],
                    "overlay_url": f"/v1/scans/{row['id']}/overlay",
                    "student": {"name": row["name"], "series": row["series"], "class_name": row["class_name"], "call_number": row["call_number"]} if row["name"] else None,
                    "status": result["status"],
                    "score": result["score"],
                    "answers": result["answers"],
                    "created_at": row["created_at"],
                }
            )
        if format == "json":
            with connect(app.state.database_url) as connection:
                exam_rules = connection.execute("SELECT answer_key_json, annulled_policy FROM exams WHERE id = %s", (exam_id,)).fetchone()
            return Response(content=_json({"exam_id": exam_id, "questions": exam["question_count"], "answer_key": json.loads(exam_rules["answer_key_json"]), "annulled_policy": exam_rules["annulled_policy"], "results": results}), media_type="application/json")
        if format == "pdf":
            from reportlab.lib.pagesizes import A4
            from reportlab.pdfgen.canvas import Canvas

            buffer = BytesIO()
            document = Canvas(buffer, pagesize=A4)
            page_width, page_height = A4
            document.setTitle(f"Resultados da avaliação {exam_id}")
            document.setFont("Helvetica-Bold", 16)
            document.drawString(42, page_height - 48, "Resultados da avaliação")
            document.setFont("Helvetica", 8)
            document.drawString(42, page_height - 64, f"Avaliação: {exam['title']} · Leituras: {len(results)}")
            y = page_height - 92
            for item in results:
                student = item["student"] or {}
                score = item["score"]
                name = student.get("name") or "Aluno para identificar"
                status = "Revisada" if item["status"] == "reviewed" else "Pendente de revisão"
                if score.get("value") is None:
                    score_text = "Pendente"
                else:
                    key = json.loads(exam["answer_key_json"])
                    correct = sum(
                        1 for answer in item["answers"]
                        if key[int(answer["question"]) - 1] is not None
                        and answer.get("choice") == key[int(answer["question"]) - 1]
                    )
                    score_text = f"{correct} acertos"
                document.setFont("Helvetica-Bold", 9)
                document.drawString(42, y, f"{student.get('call_number', '—')}  {name[:48]}")
                document.setFont("Helvetica", 8)
                detail = f"{student.get('class_name') or 'Turma não identificada'} · {status} · {score_text}"
                document.drawString(58, y - 12, detail[:105])
                y -= 30
                if y < 52:
                    document.showPage()
                    y = page_height - 48
            document.save()
            return Response(content=buffer.getvalue(), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="resultados-{exam_id}.pdf"'})
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(["nome", "serie", "turma", "numero_chamada", "status", "nota", "nota_maxima", "nota_provisoria", "respostas_json"])
        for item in results:
            student = item["student"] or {}
            score = item["score"]
            writer.writerow(
                [student.get("name"), student.get("series"), student.get("class_name"), student.get("call_number"), item["status"], score.get("value"), score.get("max"), str(bool(score.get("provisional"))).lower(), _json(item["answers"])]
            )
        data = "\ufeff" + stream.getvalue()
        return Response(content=data.encode("utf-8"), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="resultados-{exam_id}.csv"'})

    return app
