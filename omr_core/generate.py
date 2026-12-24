"""CLI para criar o JSON do layout e a folha PDF correspondente."""

from __future__ import annotations

import argparse
from pathlib import Path

from omr_core.layout import create_layout, read_layout, write_layout
from omr_core.render import render_pdf


def main() -> None:
    parser = argparse.ArgumentParser(description="Gera o layout JSON e uma folha OMR em PDF.")
    parser.add_argument("--questions", type=int, default=10)
    parser.add_argument("--choices", type=int, default=5)
    parser.add_argument("--title", default="Folha de respostas")
    parser.add_argument("--out-dir", type=Path, default=Path("samples"))
    parser.add_argument("--print-size", choices=("A4", "A5", "A6", "A7"))
    parser.add_argument("--a4-sheet", type=int, choices=(1, 2, 4, 6, 8, 12), help="Repete a folha em uma A4 para recortar.")
    args = parser.parse_args()
    if args.a4_sheet and args.print_size:
        parser.error("Use --print-size para um PDF pequeno ou --a4-sheet para repetições em uma A4.")
    try:
        layout = create_layout(question_count=args.questions, choice_count=args.choices, title=args.title)
    except ValueError as exc:
        parser.error(str(exc))
    version = int(layout["layout_version"])
    variant = f"q{args.questions}_c{args.choices}"
    json_path = args.out_dir / f"template_layout_v{version}_{variant}.json"
    print_size = args.print_size or "A4"
    copies_per_a4 = args.a4_sheet or 1
    output_label = f"{copies_per_a4}up" if args.a4_sheet else print_size
    pdf_path = args.out_dir / f"template_v{version}_{variant}_{output_label}.pdf"
    write_layout(layout, json_path)
    render_pdf(read_layout(json_path), pdf_path, print_size=print_size, copies_per_a4=copies_per_a4)
    print(f"Layout: {json_path}")
    print(f"PDF: {pdf_path}")
    profiles = {profile["paper_size"]: profile for profile in layout["print_profiles"]}
    if args.a4_sheet and copies_per_a4 in {1, 2, 4, 8}:
        profile_name = {1: "A4", 2: "A5", 4: "A6", 8: "A7"}[copies_per_a4]
        scale = float(profiles[profile_name]["scale"])
        bubble_size = float(profiles[profile_name]["bubble_diameter_mm"])
    elif args.a4_sheet:
        scale = 1 / 3 if copies_per_a4 == 6 else 1 / 4
        bubble_size = 4.2 * scale
    else:
        scale = float(profiles[print_size]["scale"])
        bubble_size = float(profiles[print_size]["bubble_diameter_mm"])
    print(f"Escala linear: {scale * 100:.2f}%; bolha: {bubble_size:.2f} mm.")
    if scale < 1:
        print("Aviso: a legibilidade e o preenchimento deste tamanho ainda precisam ser validados em impressão real.")


if __name__ == "__main__":
    main()
