"""Operações de imagem, layout e pontuação compartilhadas pelas rotas da API."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageOps, UnidentifiedImageError

from omr_api.problem import ApiProblem
from omr_core.detect import rectify_page
from omr_core.layout import create_layout

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
THRESHOLDS_PATH = Path(__file__).resolve().parent.parent / "omr_core/config/thresholds_v1.json"
DEFAULT_TITLE = "Folha de respostas"


def load_thresholds() -> dict[str, float]:
    return json.loads(THRESHOLDS_PATH.read_text(encoding="utf-8"))


def build_layout(question_count: int, choice_count: int, title: str | None = None) -> dict[str, Any]:
    try:
        return create_layout(
            question_count=question_count,
            choice_count=choice_count,
            title=DEFAULT_TITLE if title is None else title,
        )
    except ValueError as exc:
        raise ApiProblem(422, "invalid_layout", str(exc)) from exc


def read_upload(data: bytes) -> bytes:
    if len(data) > MAX_UPLOAD_BYTES:
        raise ApiProblem(413, "file_too_large", "O arquivo excede o limite de 20 MB.")
    return data


def decode_image(data: bytes) -> NDArray[np.uint8]:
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


def encode_overlay(
    image: NDArray[np.uint8],
    layout: dict[str, Any],
    result: dict[str, Any],
    cfg: dict[str, float],
) -> bytes:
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
        raise ApiProblem(500, "overlay_failed", "Não foi possível gerar a imagem de conferência.")
    return encoded.tobytes()


def write_overlay(
    image: NDArray[np.uint8],
    layout: dict[str, Any],
    result: dict[str, Any],
    cfg: dict[str, float],
    path: Path,
) -> None:
    try:
        encoded = encode_overlay(image, layout, result, cfg)
    except ApiProblem as exc:
        raise ApiProblem(500, "overlay_failed", "Não foi possível gravar a imagem de auditoria.") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)


def preflight_image(image: NDArray[np.uint8], layout: dict[str, Any]) -> dict[str, Any]:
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


def score_result(
    result: dict[str, Any],
    answer_key: list[str | None],
    weights: list[float],
    *,
    manual: bool,
    annulled_policy: str = "credit",
) -> dict[str, Any]:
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
