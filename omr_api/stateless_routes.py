"""Rotas sem estado para leitura e prévia de folhas OMR (sem banco de dados)."""

from __future__ import annotations

import base64
import json
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI, File, Form, UploadFile

from omr_api.problem import ApiProblem
from omr_api.processing import (
    MAX_UPLOAD_BYTES,
    build_layout,
    decode_image,
    encode_overlay,
    preflight_image,
    read_upload,
    score_result,
)
from omr_core.detect import OMRError
from omr_core.read import read_array


def parse_answer_key(raw: str, questions: int, choices: int) -> list[str | None]:
    text = raw.strip()
    if text.startswith("["):
        try:
            values = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ApiProblem(
                422,
                "invalid_answer_key",
                "Gabarito inválido: envie uma lista JSON ou alternativas separadas por vírgula.",
            ) from exc
        if not isinstance(values, list):
            raise ApiProblem(
                422,
                "invalid_answer_key",
                "Gabarito inválido: envie uma lista JSON ou alternativas separadas por vírgula.",
            )
    else:
        values = [part.strip() for part in text.split(",")]
    if len(values) != questions:
        raise ApiProblem(
            422,
            "invalid_answer_key",
            f"O gabarito precisa ter {questions} entradas, uma por questão.",
        )
    allowed = {chr(ord("A") + offset) for offset in range(choices)}
    normalized: list[str | None] = []
    for value in values:
        if value is None or (isinstance(value, str) and not value.strip()):
            normalized.append(None)
        elif isinstance(value, str) and value.strip().upper() in allowed:
            normalized.append(value.strip().upper())
        else:
            raise ApiProblem(
                422,
                "invalid_answer_key",
                "O gabarito contém uma alternativa que não existe neste modelo de folha.",
            )
    return normalized


def apply_stateless_checks(result: dict[str, Any], layout: dict[str, Any]) -> dict[str, Any]:
    qr = result.get("qr")
    if isinstance(qr, dict) and qr.get("state") == "read":
        payload = qr.get("payload")
        qr_layout = payload.get("layout_id") if isinstance(payload, dict) else None
        if qr_layout is not None and qr_layout != layout["layout_id"]:
            reasons = result.setdefault("review_reasons", [])
            if "qr_layout_mismatch" not in reasons:
                reasons.append("qr_layout_mismatch")
            result["status"] = "needs_review"
    return result


async def _read_image_upload(file: UploadFile) -> bytes:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    return read_upload(data)


def register_stateless_routes(
    app: FastAPI,
    *,
    require_api_key: Callable[..., Awaitable[None]],
    thresholds: dict[str, float],
) -> None:
    @app.post("/v1/read", dependencies=[Depends(require_api_key)])
    async def read_stateless(
        file: UploadFile = File(...),
        questions: int = Form(...),
        choices: int = Form(...),
        title: str | None = Form(default=None),
        answer_key: str | None = Form(default=None),
        include_overlay: bool = Form(default=False),
    ) -> dict[str, Any]:
        image = decode_image(await _read_image_upload(file))
        layout = build_layout(questions, choices, title)
        try:
            result = read_array(image, layout, thresholds)
        except OMRError as exc:
            raise ApiProblem(422, exc.code, exc.message) from exc
        apply_stateless_checks(result, layout)

        if answer_key is not None and answer_key.strip():
            parsed_key = parse_answer_key(answer_key, questions, choices)
            score = score_result(result, parsed_key, [1.0] * questions, manual=True)
            score["provisional"] = True
            result["score"] = score
            result["correct_count"] = sum(
                1
                for answer, key in zip(result["answers"], parsed_key, strict=True)
                if key is not None and answer.get("choice") == key
            )

        if include_overlay:
            result["overlay_png_base64"] = base64.b64encode(encode_overlay(image, layout, result, thresholds)).decode("ascii")
        return result


def stateless_preflight(data: bytes, questions: int, choices: int, title: str | None = None) -> dict[str, Any]:
    image = decode_image(read_upload(data))
    layout = build_layout(questions, choices, title)
    return preflight_image(image, layout)
