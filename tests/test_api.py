from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import cv2
import httpx2
from psycopg import connect as pg_connect

from omr_api.app import create_app
from omr_api.database import normalize_database_url
from omr_core.layout import create_layout
from omr_core.render import render_pdf
from omr_core.synthetic import render_synthetic

_RAW_TEST_DATABASE_URL = os.environ.get("OMR_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL_TEST")
TEST_DATABASE_URL = normalize_database_url(_RAW_TEST_DATABASE_URL) if _RAW_TEST_DATABASE_URL else None


def _database_url_for_schema(base_url: str, schema: str) -> str:
    parts = urlsplit(base_url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "options"]
    query.append(("options", f"-csearch_path={schema}"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


@unittest.skipUnless(TEST_DATABASE_URL, "Defina OMR_TEST_DATABASE_URL (PostgreSQL/Neon de teste) para rodar os testes da API.")
class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        assert TEST_DATABASE_URL is not None
        self.schema = f"omr_test_{uuid4().hex}"
        with pg_connect(TEST_DATABASE_URL, autocommit=True) as admin:
            admin.execute(f'CREATE SCHEMA "{self.schema}"')
        self.database_url = _database_url_for_schema(TEST_DATABASE_URL, self.schema)
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.app = create_app(database_url=self.database_url, api_key="test-key", data_dir=self.root)
        self.headers = {"X-API-Key": "test-key"}

    def tearDown(self) -> None:
        try:
            with pg_connect(TEST_DATABASE_URL, autocommit=True) as admin:
                admin.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
        finally:
            self.tempdir.cleanup()

    def request(self, method: str, url: str, **kwargs: object) -> httpx2.Response:
        async def send() -> httpx2.Response:
            transport = httpx2.ASGITransport(app=self.app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(send())

    def create_class(self) -> str:
        response = self.request(
            "POST",
            "/v1/classes",
            headers=self.headers,
            json={"name": "7A", "students": [{"name": "Aluno Exemplo", "series": "7º", "call_number": 42}]},
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["id"]

    def create_exam(self) -> str:
        response = self.request(
            "POST",
            "/v1/exams",
            headers=self.headers,
            json={"title": "Avaliação", "questions": 3, "choices": 5, "answer_key": ["B", "D", None]},
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["id"]

    def make_scan(self) -> bytes:
        layout = create_layout(question_count=3, choice_count=5, title="Avaliação")
        template_path = self.root / "template.pdf"
        render_pdf(layout, template_path)
        image = render_synthetic(layout, {1: "B", 2: "D"}, attendance=42, template_pdf=template_path)
        success, encoded = cv2.imencode(".png", image)
        self.assertTrue(success)
        return encoded.tobytes()

    def test_auth_class_exam_and_template(self) -> None:
        self.assertEqual(self.request("GET", "/v1/health").status_code, 200)
        denied = self.request("GET", "/v1/exams")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json()["error"]["code"], "invalid_api_key")

        class_id = self.create_class()
        exam_id = self.create_exam()
        students = self.request("GET", f"/v1/classes/{class_id}/students", headers=self.headers)
        self.assertEqual(students.json()[0]["call_number"], 42)

        pdf = self.request("GET", f"/v1/exams/{exam_id}/template?format=pdf&print_size=A7", headers=self.headers)
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.headers["content-type"], "application/pdf")
        png = self.request("GET", f"/v1/exams/{exam_id}/template?format=png", headers=self.headers)
        self.assertEqual(png.status_code, 200)
        self.assertEqual(png.headers["content-type"], "image/png")

    def test_scan_is_review_only_until_human_confirms(self) -> None:
        exam_id = self.create_exam()
        class_id = self.create_class()
        image_data = self.make_scan()
        response = self.request(
            "POST",
            "/v1/scans",
            headers=self.headers,
            data={"exam_id": exam_id, "class_id": class_id},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(response.status_code, 201, response.text)
        initial = response.json()
        self.assertEqual(initial["status"], "needs_review")
        self.assertIsNone(initial["score"]["value"])
        self.assertEqual(initial["attendance"]["value"], 42)
        overlay = self.request("GET", initial["overlay_url"], headers=self.headers)
        self.assertEqual(overlay.status_code, 200)
        self.assertEqual(overlay.headers["content-type"], "image/png")

        duplicate = self.request(
            "POST",
            "/v1/scans",
            headers=self.headers,
            data={"exam_id": exam_id, "class_id": class_id},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["error"]["code"], "duplicate_scan")

        student_id = initial["student"]["id"]
        reviewed = self.request(
            "PATCH",
            f"/v1/scans/{initial['id']}",
            headers=self.headers,
            json={"student_id": student_id, "answers": {"1": "B", "2": "D", "3": None}, "model_confirmed": True},
        )
        self.assertEqual(reviewed.status_code, 200)
        self.assertEqual(reviewed.json()["status"], "reviewed")
        self.assertEqual(reviewed.json()["score"], {"value": 3.0, "max": 3.0, "provisional": False})

        fetched = self.request("GET", f"/v1/scans/{initial['id']}", headers=self.headers).json()
        self.assertEqual(fetched["answers"][0]["choice"], "B")

    def test_invalid_upload_has_standard_error(self) -> None:
        exam_id = self.create_exam()
        class_id = self.create_class()
        response = self.request(
            "POST",
            "/v1/scans",
            headers=self.headers,
            data={"exam_id": exam_id, "class_id": class_id},
            files={"file": ("not-image.txt", b"not an image", "text/plain")},
        )
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json()["error"]["code"], "invalid_image")

    def test_manual_review_can_be_completed_with_ambiguous_answer(self) -> None:
        exam_id = self.create_exam()
        class_id = self.create_class()
        created = self.request(
            "POST", "/v1/scans", headers=self.headers,
            data={"exam_id": exam_id, "class_id": class_id},
            files={"file": ("scan.png", self.make_scan(), "image/png")},
        ).json()
        reviewed = self.request(
            "PATCH", f"/v1/scans/{created['id']}", headers=self.headers,
            json={"student_id": created["student"]["id"], "answers": {"1": "MULTIPLE", "2": "D", "3": None}, "model_confirmed": True, "complete_with_ambiguous": True},
        )
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertEqual(reviewed.json()["status"], "reviewed")
        self.assertEqual(reviewed.json()["score"]["value"], 2.0)
        results = self.request("GET", f"/v1/exams/{exam_id}/results?format=json", headers=self.headers).json()
        self.assertEqual(results["results"][0]["status"], "reviewed")

    def test_phone_pairing_preflight_and_scan_results(self) -> None:
        exam_id = self.create_exam()
        class_id = self.create_class()
        created = self.request(
            "POST",
            "/v1/pairings",
            headers=self.headers,
            json={"exam_id": exam_id, "class_id": class_id, "base_url": "https://gabarito.local:8000"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        pairing = created.json()
        self.assertTrue(pairing["qr_data_url"].startswith("data:image/png;base64,"))
        token = parse_qs(urlsplit(pairing["join_url"]).query)["pair_token"][0]
        home = self.request("GET", f"/?pair_token={token}")
        self.assertEqual(home.status_code, 200)
        self.assertIn(token, str(home.url))
        self.assertIn("feedback-respostas-20261223-12", home.text)
        self.assertIn("no-store", home.headers["cache-control"])
        image_data = self.make_scan()
        preflight = self.request(
            "POST",
            f"/v1/pairings/join/{token}/preflight",
            files={"file": ("preview.png", image_data, "image/png")},
        )
        self.assertEqual(preflight.status_code, 200, preflight.text)
        self.assertTrue(preflight.json()["all_markers_visible"])
        submitted = self.request(
            "POST",
            f"/v1/pairings/join/{token}/scans",
            files={"file": ("capture.png", image_data, "image/png")},
        )
        self.assertEqual(submitted.status_code, 201, submitted.text)
        desktop = self.request("GET", f"/v1/pairings/{pairing['id']}", headers=self.headers)
        self.assertEqual(desktop.status_code, 200)
        self.assertEqual(len(desktop.json()["scans"]), 1)

    def test_roster_batch_creates_multipage_pdf_and_numbered_sheets(self) -> None:
        created_class = self.request(
            "POST",
            "/v1/classes",
            headers=self.headers,
            json={
                "name": "7A",
                "students": [
                    {"name": "Ana Silva", "series": "7º", "call_number": 1},
                    {"name": "João Lima", "series": "7º", "call_number": 2},
                ],
            },
        )
        self.assertEqual(created_class.status_code, 201)
        exam_id = self.create_exam()
        roster = "nome,serie,turma,numero_chamada,matricula\nAna Silva,7º,7A,1,A1\nJoão Lima,7º,7A,2,J2\n".encode()
        queued = self.request(
            "POST",
            f"/v1/exams/{exam_id}/sheets/batch",
            headers=self.headers,
            data={"output_format": "pdf"},
            files={"file": ("lista.csv", roster, "text/csv")},
        )
        self.assertEqual(queued.status_code, 202, queued.text)
        job_id = queued.json()["job_id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            job = self.request("GET", f"/v1/jobs/{job_id}", headers=self.headers).json()
            if job["status"] in {"complete", "failed"}:
                break
            time.sleep(0.02)
        self.assertEqual(job["status"], "complete", job)
        self.assertEqual(job["progress"], 2)
        self.assertEqual([item["state"] for item in job["report"]], ["generated", "generated"])
        download = self.request("GET", f"/v1/jobs/{job_id}/download", headers=self.headers)
        self.assertEqual(download.status_code, 200)
        import pypdfium2 as pdfium

        pdf_path = self.root / "roster-result.pdf"
        pdf_path.write_bytes(download.content)
        document = pdfium.PdfDocument(str(pdf_path))
        self.assertEqual(len(document), 2)
        document.close()

    def test_roster_batch_uses_registered_class_without_spreadsheet(self) -> None:
        created_class = self.request(
            "POST", "/v1/classes", headers=self.headers,
            json={"name": "7A", "students": [
                {"name": "Ana Silva", "series": "7º", "call_number": 1},
                {"name": "João Lima", "series": "7º", "call_number": 2},
            ]},
        )
        self.assertEqual(created_class.status_code, 201)
        exam_id = self.create_exam()
        queued = self.request(
            "POST", f"/v1/exams/{exam_id}/sheets/batch", headers=self.headers,
            data={"class_id": created_class.json()["id"], "output_format": "pdf"},
        )
        self.assertEqual(queued.status_code, 202, queued.text)
        job_id = queued.json()["job_id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            job = self.request("GET", f"/v1/jobs/{job_id}", headers=self.headers).json()
            if job["status"] in {"complete", "failed"}:
                break
            time.sleep(0.02)
        self.assertEqual(job["status"], "complete", job)
        self.assertEqual(job["progress"], 2)

    def test_scan_batch_keeps_success_when_another_file_is_invalid(self) -> None:
        exam_id = self.create_exam()
        class_id = self.create_class()
        image_data = self.make_scan()
        queued = self.request(
            "POST",
            "/v1/scans",
            headers=self.headers,
            data={"exam_id": exam_id, "class_id": class_id},
            files=[
                ("files", ("scan.png", image_data, "image/png")),
                ("files", ("bad.txt", b"not an image", "text/plain")),
            ],
        )
        self.assertEqual(queued.status_code, 202, queued.text)
        job_id = queued.json()["job_id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            job = self.request("GET", f"/v1/jobs/{job_id}", headers=self.headers).json()
            if job["status"] in {"complete", "failed"}:
                break
            time.sleep(0.02)
        self.assertEqual(job["status"], "complete", job)
        states = [item["state"] for item in job["report"]]
        self.assertIn("review", states)
        self.assertIn("rejected", states)

    def test_results_export_has_manual_score_and_provisional_rows(self) -> None:
        exam_id = self.create_exam()
        class_id = self.create_class()
        image_data = self.make_scan()
        scan = self.request(
            "POST",
            "/v1/scans",
            headers=self.headers,
            data={"exam_id": exam_id, "class_id": class_id},
            files={"file": ("scan.png", image_data, "image/png")},
        ).json()
        csv_export = self.request("GET", f"/v1/exams/{exam_id}/results?format=csv", headers=self.headers)
        self.assertEqual(csv_export.status_code, 200)
        self.assertIn("nota_provisoria".encode(), csv_export.content.lower())
        self.assertIn(scan["status"].encode(), csv_export.content)

    def test_stateless_read_returns_answers_without_persisting(self) -> None:
        image_data = self.make_scan()
        response = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "3", "choices": "5"},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["attendance"]["value"], 42)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("thresholds_not_calibrated", result["review_reasons"])
        self.assertEqual([answer["choice"] for answer in result["answers"]], ["B", "D", None])
        self.assertEqual(result["qr"]["state"], "read")
        self.assertNotIn("score", result)
        self.assertNotIn("correct_count", result)
        self.assertNotIn("overlay_png_base64", result)
        with pg_connect(self.database_url) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM scans").fetchone()[0], 0)

    def test_stateless_read_scores_only_when_answer_key_is_sent(self) -> None:
        image_data = self.make_scan()
        files = {"file": ("scan.png", image_data, "image/png")}
        scored = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "3", "choices": "5", "answer_key": "B,D,C"},
            files=files,
        )
        self.assertEqual(scored.status_code, 200, scored.text)
        body = scored.json()
        self.assertEqual(body["score"], {"value": 2.0, "max": 3.0, "provisional": True})
        self.assertEqual(body["correct_count"], 2)

        annulled = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "3", "choices": "5", "answer_key": '["B","B",null]', "include_overlay": "true"},
            files=files,
        )
        self.assertEqual(annulled.status_code, 200, annulled.text)
        annulled_body = annulled.json()
        self.assertEqual(annulled_body["score"], {"value": 2.0, "max": 3.0, "provisional": True})
        self.assertEqual(annulled_body["correct_count"], 1)
        overlay = base64.b64decode(annulled_body["overlay_png_base64"])
        self.assertTrue(overlay.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_stateless_read_flags_qr_layout_mismatch_and_validates_input(self) -> None:
        image_data = self.make_scan()
        mismatch = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "3", "choices": "4"},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(mismatch.status_code, 200, mismatch.text)
        self.assertIn("qr_layout_mismatch", mismatch.json()["review_reasons"])
        self.assertEqual(mismatch.json()["status"], "needs_review")

        bad_key = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "3", "choices": "5", "answer_key": "A,B"},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(bad_key.status_code, 422)
        self.assertEqual(bad_key.json()["error"]["code"], "invalid_answer_key")

        bad_choice = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "3", "choices": "5", "answer_key": "A,B,F"},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(bad_choice.status_code, 422)
        self.assertEqual(bad_choice.json()["error"]["code"], "invalid_answer_key")

        bad_layout = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "101", "choices": "5"},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(bad_layout.status_code, 422)
        self.assertEqual(bad_layout.json()["error"]["code"], "invalid_layout")

        bad_image = self.request(
            "POST",
            "/v1/read",
            headers=self.headers,
            data={"questions": "3", "choices": "5"},
            files={"file": ("bad.txt", b"not an image", "text/plain")},
        )
        self.assertEqual(bad_image.status_code, 415)
        self.assertEqual(bad_image.json()["error"]["code"], "invalid_image")

        denied = self.request(
            "POST",
            "/v1/read",
            data={"questions": "3", "choices": "5"},
            files={"file": ("scan.png", image_data, "image/png")},
        )
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json()["error"]["code"], "invalid_api_key")

    def test_preflight_supports_stateless_layout_and_legacy_exam_query(self) -> None:
        image_data = self.make_scan()
        stateless = self.request(
            "POST",
            "/v1/preflight",
            headers=self.headers,
            data={"questions": "3", "choices": "5"},
            files={"file": ("preview.png", image_data, "image/png")},
        )
        self.assertEqual(stateless.status_code, 200, stateless.text)
        body = stateless.json()
        self.assertEqual(body["markers"], [0, 1, 2, 3])
        self.assertTrue(body["all_markers_visible"])
        self.assertIsInstance(body["laplacian_variance"], float)

        missing_layout = self.request(
            "POST",
            "/v1/preflight",
            headers=self.headers,
            files={"file": ("preview.png", image_data, "image/png")},
        )
        self.assertEqual(missing_layout.status_code, 422)
        self.assertEqual(missing_layout.json()["error"]["code"], "invalid_layout")

        exam_id = self.create_exam()
        legacy = self.request(
            "POST",
            f"/v1/preflight?exam_id={exam_id}",
            headers=self.headers,
            files={"file": ("preview.png", image_data, "image/png")},
        )
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertTrue(legacy.json()["all_markers_visible"])


if __name__ == "__main__":
    unittest.main()
