"""Criação e validação do JSON de layout da folha OMR."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from math import sqrt
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Bubble:
    question: int
    choice: str
    cx_mm: float
    cy_mm: float
    diameter_mm: float


@dataclass(frozen=True, slots=True)
class Marker:
    marker_id: int
    x_mm: float
    y_mm: float
    size_mm: float
    quiet_zone_mm: float


def create_layout(*, question_count: int = 10, choice_count: int = 5, title: str = "Folha de respostas") -> dict[str, object]:
    """Return a versioned A4 portrait layout or raise ValueError if it cannot fit."""
    if not 1 <= question_count <= 100:
        raise ValueError("A quantidade de questões deve ficar entre 1 e 100.")
    if not 2 <= choice_count <= 5:
        raise ValueError("A quantidade de alternativas deve ficar entre 2 e 5.")
    if not title.strip():
        raise ValueError("O título não pode ficar vazio.")

    page_width, page_height = 210.0, 297.0
    margin = 10.0
    marker_size, quiet_zone = 12.0, 3.0
    bubble_size, pitch = 4.2, 5.6
    columns = min(5, (question_count + 4) // 5)
    question_top, question_bottom = 119.0, 266.0
    row_count = (question_count + columns - 1) // columns
    row_pitch = min(14.0, (question_bottom - question_top) / max(1, row_count - 1))
    group_width = 10.5 + 4 * pitch + bubble_size / 2
    column_gap = 3.0
    total_width = group_width * columns + column_gap * (columns - 1)
    if row_pitch < bubble_size + 1.0 or total_width > page_width - 20.0:
        raise ValueError(
            f"{question_count} questões com {choice_count} alternativas não cabem na folha A4 "
            "com bolhas de 4,2 mm e espaçamento mínimo de 1 mm. Reduza a quantidade."
        )

    markers = [
        Marker(0, margin + quiet_zone, margin + quiet_zone, marker_size, quiet_zone),
        Marker(1, page_width - margin - quiet_zone - marker_size, margin + quiet_zone, marker_size, quiet_zone),
        Marker(2, page_width - margin - quiet_zone - marker_size, page_height - margin - quiet_zone - marker_size, marker_size, quiet_zone),
        Marker(3, margin + quiet_zone, page_height - margin - quiet_zone - marker_size, marker_size, quiet_zone),
    ]

    questions: list[dict[str, object]] = []
    start_x = (page_width - total_width) / 2.0
    row_start = question_top
    for question in range(1, question_count + 1):
        column = (question - 1) // row_count
        row = (question - 1) % row_count
        cx = start_x + column * (group_width + column_gap)
        cy = row_start + row * row_pitch
        questions.append({
            "number": question,
            "label_x_mm": round(cx, 3),
            "label_y_mm": round(cy, 3),
            "bubbles": [
                asdict(Bubble(question, chr(ord("A") + choice), round(cx + 10.5 + choice * pitch, 3), round(cy, 3), bubble_size))
                for choice in range(choice_count)
            ],
        })

    attendance_bubbles = []
    for digit_position, y in enumerate((65.0, 76.5), start=1):
        for digit in range(10):
            attendance_bubbles.append({
                "position": digit_position,
                "digit": digit,
                "cx_mm": round(44.0 + digit * pitch, 3),
                "cy_mm": y,
                "diameter_mm": bubble_size,
            })
    instruction_y = round(row_start - 12.0, 3)

    return {
        "schema_version": 1,
        "layout_id": f"omr-a4-v3-q{question_count}-c{choice_count}",
        "layout_version": 3,
        "page": {"width_mm": page_width, "height_mm": page_height, "orientation": "portrait"},
        "title": title.strip(),
        "markers": [asdict(marker) for marker in markers],
        "qr": {
            "x_mm": 166.0,
            "y_mm": 57.0,
            "size_mm": 20.0,
            "payload": {"type": "template", "layout_id": f"omr-a4-v3-q{question_count}-c{choice_count}"},
        },
        "header": {
            "student_fields": [
                {"label": "Nome", "label_x_mm": 20.0, "label_y_mm": 35.0, "line_x_mm": 42.0, "line_end_x_mm": 188.0},
                {"label": "Série", "label_x_mm": 20.0, "label_y_mm": 46.0, "line_x_mm": 34.0, "line_end_x_mm": 68.0},
                {"label": "Turma", "label_x_mm": 74.0, "label_y_mm": 46.0, "line_x_mm": 91.0, "line_end_x_mm": 126.0},
                {"label": "Data", "label_x_mm": 132.0, "label_y_mm": 46.0, "line_x_mm": 146.0, "line_end_x_mm": 188.0},
            ],
            "attendance_label": {"text": "Número da chamada", "x_mm": 20.0, "y_mm": 58.0},
            "attendance_row_labels": [
                {"text": "Dezena", "x_mm": 20.0, "y_mm": 67.0},
                {"text": "Unidade", "x_mm": 20.0, "y_mm": 78.5},
            ],
            "attendance_digit_label_offset_mm": 3.5,
            "attendance_bubbles": attendance_bubbles,
        },
        "instructions": {
            "text": "Preencha completamente uma bolha por questão.",
            "x_mm": 20.0,
            "y_mm": instruction_y,
            "example_label": "Exemplo:",
            "example_label_x_mm": 88.0,
            "correct_cx_mm": 121.0,
            "incorrect_cx_mm": 164.0,
            "example_cy_mm": round(instruction_y - 0.7, 3),
        },
        "questions": questions,
        "print_scale": "100%",
        "print_profiles": [
            {
                "paper_size": f"A{4 + step}",
                "scale": round(1 / sqrt(2**step), 8),
                "width_mm": round(page_width / sqrt(2**step), 3),
                "height_mm": round(page_height / sqrt(2**step), 3),
                "bubble_diameter_mm": round(bubble_size / sqrt(2**step), 3),
            }
            for step in range(4)
        ],
    }


def write_layout(layout: dict[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_layout(path: Path) -> dict[str, object]:
    layout = json.loads(path.read_text(encoding="utf-8"))
    if layout.get("schema_version") != 1 or not isinstance(layout.get("questions"), list):
        raise ValueError("JSON de layout inválido ou versão não suportada.")
    return layout
