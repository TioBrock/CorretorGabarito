"""Renderizador PDF; todas as posições geométricas vêm do JSON de layout."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from typing import Any

import cv2
from PIL import Image
import segno
from reportlab.lib.colors import Color, black, white
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas


def _y(page_height: float, top_y: float) -> float:
    return (page_height - top_y) * mm


def render_pdf(layout: dict[str, Any], output: Path, *, print_size: str = "A4", copies_per_a4: int = 1) -> None:
    page = layout["page"]
    width, height = float(page["width_mm"]), float(page["height_mm"])
    profiles = {str(profile["paper_size"]): profile for profile in layout["print_profiles"]}
    if copies_per_a4 not in (1, 2, 4, 6, 8, 12):
        raise ValueError("A folha A4 aceita 1, 2, 4, 6, 8 ou 12 cópias.")
    if copies_per_a4 > 1 and print_size != "A4":
        raise ValueError("Escolha o tamanho de página ou a folha A4 com cópias, não os dois.")
    if print_size not in profiles:
        raise ValueError(f"Tamanho de impressão não suportado: {print_size}.")

    output.parent.mkdir(parents=True, exist_ok=True)
    if copies_per_a4 == 1:
        profile = profiles[print_size]
        scale = float(profile["scale"])
        canvas = Canvas(str(output), pagesize=(width * scale * mm, height * scale * mm), pageCompression=1)
    else:
        sheet_width, sheet_height = (height, width) if copies_per_a4 in {2, 8} else (width, height)
        canvas = Canvas(str(output), pagesize=(sheet_width * mm, sheet_height * mm), pageCompression=1)
    canvas.setTitle(str(layout["title"]))
    canvas.setAuthor("CorretorGabarito")
    canvas.setSubject(f"Layout {layout['layout_id']}; {print_size}; cópias por A4: {copies_per_a4}")

    if copies_per_a4 == 1:
        canvas.saveState()
        canvas.scale(float(profiles[print_size]["scale"]), float(profiles[print_size]["scale"]))
        _draw_form(canvas, layout)
        canvas.restoreState()
    else:
        sheet_width, sheet_height = (height, width) if copies_per_a4 in {2, 8} else (width, height)
        columns, rows = {2: (2, 1), 4: (2, 2), 6: (2, 3), 8: (4, 2), 12: (3, 4)}[copies_per_a4]
        cell_width, cell_height = sheet_width / columns, sheet_height / rows
        scale = min(cell_width / width, cell_height / height)
        canvas.setStrokeColor(Color(0.72, 0.72, 0.72))
        canvas.setLineWidth(0.2)
        for col in range(1, columns):
            canvas.line(col * cell_width * mm, 0, col * cell_width * mm, sheet_height * mm)
        for row in range(1, rows):
            canvas.line(0, row * cell_height * mm, sheet_width * mm, row * cell_height * mm)
        for row in range(rows):
            for col in range(columns):
                cell_x = col * cell_width
                cell_y = sheet_height - (row + 1) * cell_height
                canvas.saveState()
                canvas.translate(
                    (cell_x + (cell_width - width * scale) / 2) * mm,
                    (cell_y + (cell_height - height * scale) / 2) * mm,
                )
                canvas.scale(scale, scale)
                _draw_form(canvas, layout)
                canvas.restoreState()

    canvas.showPage()
    canvas.save()


def _draw_form(canvas: Canvas, layout: dict[str, Any]) -> None:
    page = layout["page"]
    width, height = float(page["width_mm"]), float(page["height_mm"])

    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    for marker in layout["markers"]:
        size = float(marker["size_mm"])
        quiet = float(marker["quiet_zone_mm"])
        x, y = float(marker["x_mm"]), float(marker["y_mm"])
        canvas.setFillColor(white)
        canvas.rect((x - quiet) * mm, (height - y - size - quiet) * mm, (size + 2 * quiet) * mm, (size + 2 * quiet) * mm, fill=1, stroke=0)
        pixels = cv2.aruco.generateImageMarker(dictionary, int(marker["marker_id"]), 240)
        image = Image.fromarray(pixels, mode="L")
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        buffer.seek(0)
        canvas.drawImage(ImageReader(buffer), x * mm, (height - y - size) * mm, size * mm, size * mm, mask="auto")

    canvas.setFillColor(black)
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawCentredString(width * mm / 2, _y(height, 22.0), str(layout["title"]))
    canvas.setFont("Helvetica", 8)
    for field in layout["header"]["student_fields"]:
        canvas.drawString(float(field["label_x_mm"]) * mm, _y(height, float(field["label_y_mm"])), f"{field['label']}:")
        canvas.setStrokeColor(Color(0.25, 0.25, 0.25))
        canvas.line(float(field["line_x_mm"]) * mm, _y(height, float(field["label_y_mm"]) + 0.8), float(field["line_end_x_mm"]) * mm, _y(height, float(field["label_y_mm"]) + 0.8))
        value = layout["header"].get("prefill", {}).get(str(field["label"]))
        if value:
            text = str(value)
            available = (float(field["line_end_x_mm"]) - float(field["line_x_mm"]) - 1.5) * mm
            font_size = min(8.0, available / max(1.0, pdfmetrics.stringWidth(text, "Helvetica", 8)) * 8.0)
            canvas.setFillColor(black)
            canvas.setFont("Helvetica", max(5.0, font_size))
            canvas.drawString(float(field["line_x_mm"]) * mm, _y(height, float(field["label_y_mm"])), text)
    attendance_label = layout["header"]["attendance_label"]
    canvas.drawString(float(attendance_label["x_mm"]) * mm, _y(height, float(attendance_label["y_mm"])), str(attendance_label["text"]))
    canvas.setFont("Helvetica", 6)
    for row_label in layout["header"]["attendance_row_labels"]:
        canvas.drawString(float(row_label["x_mm"]) * mm, _y(height, float(row_label["y_mm"])), str(row_label["text"]))
    for bubble in layout["header"]["attendance_bubbles"]:
        cx, cy, diameter = (float(bubble[k]) for k in ("cx_mm", "cy_mm", "diameter_mm"))
        radius = diameter * mm / 2
        canvas.setFont("Helvetica", 5.5)
        canvas.drawCentredString(cx * mm, _y(height, cy) + radius + 0.7 * mm, str(bubble["digit"]))
        attendance_value = layout["header"].get("attendance_value")
        marked = False
        if attendance_value is not None:
            digits = str(int(attendance_value)).zfill(2)
            marked = int(digits[int(bubble["position"]) - 1]) == int(bubble["digit"])
        canvas.circle(cx * mm, _y(height, cy), radius, stroke=1, fill=1 if marked else 0)

    qr_data = layout["qr"]["payload"]
    qr = segno.make(json.dumps(qr_data, ensure_ascii=False, separators=(",", ":")), error="M")
    qr_matrix = qr.matrix
    qr_spec = layout["qr"]
    qr_x, qr_top, qr_size = (float(qr_spec[k]) for k in ("x_mm", "y_mm", "size_mm"))
    module = qr_size / (len(qr_matrix) + 8)
    canvas.setFillColor(white)
    canvas.rect(qr_x * mm, (height - qr_top - qr_size) * mm, qr_size * mm, qr_size * mm, fill=1, stroke=0)
    canvas.setFillColor(black)
    for row, values in enumerate(qr_matrix):
        for col, dark in enumerate(values):
            if dark:
                x = qr_x + (col + 4) * module
                y = qr_top + (row + 4) * module
                canvas.rect(x * mm, (height - y - module) * mm, module * mm, module * mm, fill=1, stroke=0)

    instruction = layout["instructions"]
    canvas.setFont("Helvetica", 7)
    canvas.drawString(float(instruction["x_mm"]) * mm, _y(height, float(instruction["y_mm"])), str(instruction["text"]))
    canvas.drawString(float(instruction["example_label_x_mm"]) * mm, _y(height, float(instruction["y_mm"])), str(instruction["example_label"]))
    example_y = _y(height, float(instruction["example_cy_mm"]))
    canvas.setFillColor(black)
    canvas.circle(float(instruction["correct_cx_mm"]) * mm, example_y, 2.5 * mm, stroke=0, fill=1)
    canvas.setFont("Helvetica", 7)
    canvas.drawString((float(instruction["correct_cx_mm"]) + 4.0) * mm, _y(height, float(instruction["y_mm"])), "correto")
    bad_x = float(instruction["incorrect_cx_mm"])
    canvas.setLineWidth(0.7)
    canvas.line((bad_x - 2.0) * mm, example_y - 2.0 * mm, (bad_x + 2.0) * mm, example_y + 2.0 * mm)
    canvas.line((bad_x - 2.0) * mm, example_y + 2.0 * mm, (bad_x + 2.0) * mm, example_y - 2.0 * mm)
    canvas.drawString((bad_x + 4.0) * mm, _y(height, float(instruction["y_mm"])), "X ou rasura")
    for question in layout["questions"]:
        label_x, label_y = float(question["label_x_mm"]), float(question["label_y_mm"])
        canvas.setFont("Helvetica-Bold", 7)
        canvas.drawRightString((label_x + 8.0) * mm, _y(height, label_y) - 0.7 * mm, f"{question['number']}.")
        for bubble in question["bubbles"]:
            cx, cy, diameter = (float(bubble[k]) for k in ("cx_mm", "cy_mm", "diameter_mm"))
            radius = diameter * mm / 2
            canvas.setStrokeColor(black)
            canvas.circle(cx * mm, _y(height, cy), radius, stroke=1, fill=0)
            canvas.setFillColor(Color(0.55, 0.55, 0.55))
            canvas.setFont("Helvetica", 5.8)
            canvas.drawCentredString(cx * mm, _y(height, cy) - 0.7 * mm, str(bubble["choice"]))
            canvas.setFillColor(black)

    canvas.setFont("Helvetica", 6)
    canvas.setFillColor(Color(0.3, 0.3, 0.3))
    canvas.drawCentredString(width * mm / 2, 7 * mm, "Imprima em tamanho real (100%). Não ajuste à página.")
