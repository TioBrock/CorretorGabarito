"""Gera PNGs de referência preenchidos a partir do JSON de layout."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray
import pypdfium2 as pdfium

from omr_core.layout import read_layout


def render_synthetic(
    layout: dict[str, Any],
    answers: dict[int, str] | None = None,
    attendance: int | None = None,
    *,
    pixels_per_mm: float = 6.0,
    perspective: bool = False,
    template_pdf: Path | None = None,
) -> NDArray[np.uint8]:
    answers = {int(question): str(choice).upper() for question, choice in (answers or {}).items()}
    valid_questions = {int(question["number"]) for question in layout["questions"]}
    valid_choices = {str(bubble["choice"]) for question in layout["questions"] for bubble in question["bubbles"]}
    if set(answers) - valid_questions or {choice.upper() for choice in answers.values()} - valid_choices:
        raise ValueError("As respostas sintéticas precisam apontar para questões e alternativas existentes.")
    if attendance is not None and not 0 <= attendance <= 99:
        raise ValueError("Número da chamada sintético deve ficar entre 00 e 99.")
    if pixels_per_mm <= 0:
        raise ValueError("A resolução sintética deve ser maior que zero.")
    page = layout["page"]
    width = round(float(page["width_mm"]) * pixels_per_mm)
    height = round(float(page["height_mm"]) * pixels_per_mm)
    if template_pdf is not None:
        document = pdfium.PdfDocument(str(template_pdf))
        if len(document) != 1:
            raise ValueError("O modelo sintético deve ter exatamente uma página.")
        pdf_page = document[0]
        bitmap = pdf_page.render(scale=pixels_per_mm * 25.4 / 72.0)
        image = np.asarray(bitmap.to_pil().convert("L"), dtype=np.uint8).copy()
        pdf_page.close()
        document.close()
    else:
        image = np.full((height, width), 255, dtype=np.uint8)
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        for marker in layout["markers"]:
            size_px = round(float(marker["size_mm"]) * pixels_per_mm)
            marker_px = cv2.aruco.generateImageMarker(dictionary, int(marker["marker_id"]), size_px)
            x = round(float(marker["x_mm"]) * pixels_per_mm)
            y = round(float(marker["y_mm"]) * pixels_per_mm)
            image[y:y + size_px, x:x + size_px] = marker_px
        for question in layout["questions"]:
            for bubble in question["bubbles"]:
                cx = round(float(bubble["cx_mm"]) * pixels_per_mm)
                cy = round(float(bubble["cy_mm"]) * pixels_per_mm)
                radius = max(2, round(float(bubble["diameter_mm"]) * pixels_per_mm / 2))
                cv2.circle(image, (cx, cy), radius, 0, 1, cv2.LINE_AA)
                cv2.putText(image, str(bubble["choice"]), (cx - round(2.0 * pixels_per_mm / 3), cy + round(0.8 * pixels_per_mm)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.32, 178, 1, cv2.LINE_AA)

    coordinate_ppm = image.shape[1] / float(page["width_mm"])
    for question in layout["questions"]:
        marked = answers.get(int(question["number"]))
        for bubble in question["bubbles"]:
            if bubble["choice"] == marked:
                cx = round(float(bubble["cx_mm"]) * coordinate_ppm)
                cy = round(float(bubble["cy_mm"]) * coordinate_ppm)
                radius = max(1, round(float(bubble["diameter_mm"]) * coordinate_ppm / 2 * 0.66))
                cv2.circle(image, (cx, cy), radius, 20, -1, cv2.LINE_AA)

    if attendance is not None:
        digits = f"{attendance:02d}"
        for bubble in layout["header"]["attendance_bubbles"]:
            if int(bubble["digit"]) == int(digits[int(bubble["position"]) - 1]):
                cx = round(float(bubble["cx_mm"]) * coordinate_ppm)
                cy = round(float(bubble["cy_mm"]) * coordinate_ppm)
                radius = max(1, round(float(bubble["diameter_mm"]) * coordinate_ppm / 2 * 0.66))
                cv2.circle(image, (cx, cy), radius, 20, -1, cv2.LINE_AA)

    if perspective:
        image_height, image_width = image.shape
        source = np.float32([[0, 0], [image_width - 1, 0], [image_width - 1, image_height - 1], [0, image_height - 1]])
        destination = np.float32([
            [round(0.035 * image_width), round(0.02 * image_height)],
            [round(0.965 * image_width), round(0.055 * image_height)],
            [round(0.985 * image_width), round(0.97 * image_height)],
            [round(0.02 * image_width), round(0.99 * image_height)],
        ])
        transform = cv2.getPerspectiveTransform(source, destination)
        image = cv2.warpPerspective(image, transform, (image_width, image_height), borderValue=255)
    return image


def main() -> None:
    parser = argparse.ArgumentParser(description="Gera uma foto sintética de uma folha OMR conhecida.")
    parser.add_argument("--layout", type=Path, default=Path("samples/template_layout_v2_q10_c5.json"))
    parser.add_argument("--template-pdf", type=Path, default=Path("samples/template_v2_q10_c5_A4.pdf"))
    parser.add_argument("--answer", action="append", default=[], metavar="QUESTAO=LETRA")
    parser.add_argument("--attendance", type=int)
    parser.add_argument("--perspective", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("samples/synthetic_scan.png"))
    args = parser.parse_args()
    layout = read_layout(args.layout)
    answers: dict[int, str] = {}
    try:
        for value in args.answer:
            question, choice = value.split("=", 1)
            answers[int(question)] = choice.upper()
    except ValueError as exc:
        parser.error(f"Resposta inválida: {exc}")
    image = render_synthetic(layout, answers, args.attendance, perspective=args.perspective, template_pdf=args.template_pdf)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(args.output), image):
        parser.error("Não foi possível gravar a imagem de saída.")
    print(f"Imagem sintética: {args.output}")


if __name__ == "__main__":
    main()
