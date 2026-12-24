"""Leitura conservadora de bolhas na folha retificada."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageOps, UnidentifiedImageError

from omr_core.detect import OMRError, rectify_page
from omr_core.layout import read_layout
from omr_core.quality import assess_quality


def _bubble_score(gray: NDArray[np.uint8], bubble: dict[str, Any], ppm: float, radius_fraction: float) -> float:
    cx = round(float(bubble["cx_mm"]) * ppm)
    cy = round(float(bubble["cy_mm"]) * ppm)
    radius = max(2, round(float(bubble["diameter_mm"]) * ppm * radius_fraction))
    y1, y2 = max(0, cy - radius), min(gray.shape[0], cy + radius + 1)
    x1, x2 = max(0, cx - radius), min(gray.shape[1], cx + radius + 1)
    patch = gray[y1:y2, x1:x2]
    yy, xx = np.ogrid[y1:y2, x1:x2]
    mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius**2
    if patch.size == 0 or not np.any(mask):
        return 0.0
    return float((255.0 - np.mean(patch[mask], dtype=np.float64)) / 255.0)


def _decide(scores: list[float], choices: list[str], cfg: dict[str, float]) -> dict[str, Any]:
    order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    highest = scores[order[0]]
    runner_up = scores[order[1]] if len(order) > 1 else 0.0
    if highest <= cfg["blank_score_max"]:
        state, choice = "branco", None
    elif highest >= cfg["marked_score_min"] and runner_up >= cfg["marked_score_min"]:
        state, choice = "multipla", None
    elif highest >= cfg["marked_score_min"] and highest - runner_up >= cfg["decision_margin_min"]:
        state, choice = "marcada", choices[order[0]]
    else:
        state, choice = "duvidosa", None
    return {
        "state": state,
        "choice": choice,
        "candidates": [choices[index] for index in order if scores[index] >= cfg["marked_score_min"]],
        "scores": {choice_name: round(score, 4) for choice_name, score in zip(choices, scores, strict=True)},
        "score": round(highest, 4),
        "margin": round(highest - runner_up, 4),
    }


def _read_group(gray: NDArray[np.uint8], bubbles: list[dict[str, Any]], ppm: float, cfg: dict[str, float]) -> dict[str, Any]:
    ordered = sorted(bubbles, key=lambda bubble: bubble.get("choice", bubble.get("digit", 0)))
    choices = [str(bubble.get("choice", bubble.get("digit", ""))) for bubble in ordered]
    scores = [_bubble_score(gray, bubble, ppm, cfg["inner_radius_fraction"]) for bubble in ordered]
    return _decide(scores, choices, cfg)


def _read_qr(gray: NDArray[np.uint8], layout: dict[str, Any], ppm: float) -> dict[str, Any]:
    spec = layout.get("qr")
    if not isinstance(spec, dict):
        return {"state": "missing", "payload": None}
    x = round(float(spec["x_mm"]) * ppm)
    y = round(float(spec["y_mm"]) * ppm)
    size = round(float(spec["size_mm"]) * ppm)
    crop = gray[max(0, y - 2):y + size + 2, max(0, x - 2):x + size + 2]
    payload_text, _, _ = cv2.QRCodeDetector().detectAndDecode(crop)
    if not payload_text:
        return {"state": "unreadable", "payload": None}
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        return {"state": "invalid", "payload": None}
    if not isinstance(payload, dict):
        return {"state": "invalid", "payload": None}
    return {"state": "read", "payload": payload}


def read_array(image: NDArray[np.uint8], layout: dict[str, Any], cfg: dict[str, float]) -> dict[str, Any]:
    rectified = rectify_page(image, layout, float(cfg["pixels_per_mm"]))
    quality = assess_quality(image)
    ppm = rectified.pixels_per_mm
    qr = _read_qr(rectified.image, layout, ppm)
    answers = []
    for question in layout["questions"]:
        decision = _read_group(rectified.image, question["bubbles"], ppm, cfg)
        answers.append({"question": int(question["number"]), **decision})

    attendance_bubbles = layout["header"]["attendance_bubbles"]
    attendance_digits = []
    for position in sorted({int(bubble["position"]) for bubble in attendance_bubbles}):
        group = [bubble for bubble in attendance_bubbles if int(bubble["position"]) == position]
        decision = _read_group(rectified.image, group, ppm, cfg)
        attendance_digits.append({"position": position, **decision})
    attendance_value = None
    if len(attendance_digits) == 2 and all(item["state"] == "marcada" for item in attendance_digits):
        attendance_value = int("".join(str(item["choice"]) for item in attendance_digits))
    review_reasons = []
    if attendance_value is None:
        review_reasons.append("attendance_unreadable")
    if any(answer["state"] in {"multipla", "duvidosa"} for answer in answers) or any(
        item["state"] in {"multipla", "duvidosa"} for item in attendance_digits
    ):
        review_reasons.append("ambiguous_mark")
    if cfg.get("calibration_status") != "validated_real":
        review_reasons.append("thresholds_not_calibrated")
    if qr["state"] != "read":
        review_reasons.append("qr_unreadable")
    return {
        "status": "needs_review" if review_reasons else "read",
        "review_reasons": review_reasons,
        "layout_id": str(layout["layout_id"]),
        "markers": list(rectified.marker_ids),
        "quality": quality,
        "qr": qr,
        "attendance": {"value": attendance_value, "digits": attendance_digits},
        "answers": answers,
        "audit": {"calibration_status": "synthetic_only_provisional", "thresholds": cfg},
    }


def read_file(image_path: Path, layout_path: Path, config_path: Path) -> dict[str, Any]:
    try:
        image_size = image_path.stat().st_size
    except OSError as exc:
        raise OMRError("image_not_found", "Não foi possível abrir o arquivo de imagem.") from exc
    if image_size > 20 * 1024 * 1024:
        raise OMRError("file_too_large", "A imagem excede o limite de 20 MB.")
    try:
        with Image.open(image_path) as source:
            if source.format not in {"JPEG", "PNG"}:
                raise OMRError("invalid_file_type", "Envie uma imagem JPG ou PNG.")
            if source.width * source.height > 40_000_000:
                raise OMRError("image_too_large", "A imagem excede o limite de 40 megapixels.")
            corrected = ImageOps.exif_transpose(source).convert("RGB")
            image = cv2.cvtColor(np.asarray(corrected), cv2.COLOR_RGB2BGR)
    except (OSError, UnidentifiedImageError) as exc:
        raise OMRError("invalid_image", "Arquivo não é uma imagem JPG ou PNG legível.") from exc
    layout = read_layout(layout_path)
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    return read_array(image, layout, cfg)


def main() -> None:
    parser = argparse.ArgumentParser(description="Lê as bolhas de uma foto ou imagem OMR.")
    parser.add_argument("image", type=Path)
    parser.add_argument("--layout", type=Path, default=Path("samples/template_layout_v2_q10_c5.json"))
    parser.add_argument("--config", type=Path, default=Path(__file__).parent / "config/thresholds_v1.json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = read_file(args.image, args.layout, args.config)
    except OMRError as exc:
        parser.exit(2, f"{json.dumps({'code': exc.code, 'message': exc.message}, ensure_ascii=False)}\n")
    serialized = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(serialized, encoding="utf-8")
    else:
        print(serialized, end="")


if __name__ == "__main__":
    main()
