"""Validação de listas e geração das folhas individualizadas em lote."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO
import json
import re
import unicodedata
from pathlib import Path
import tempfile
from typing import Any, Callable
from zipfile import ZIP_DEFLATED, ZipFile
import xml.etree.ElementTree as ET
import posixpath
import stat
from typing import Iterable

import pypdfium2 as pdfium
from PIL import Image
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.units import mm

from omr_core.layout import create_layout
from omr_core.render import _draw_form, render_pdf


REQUIRED_COLUMNS = {"nome", "serie", "turma", "numerochamada"}
MAX_ROSTER_ROWS = 5000
MAX_BATCH_ITEMS = 100
MAX_BATCH_BYTES = 100 * 1024 * 1024
MAX_BATCH_PAGES = 100


def _header_key(value: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return re.sub(r"[^a-z0-9]", "", normalized.encode("ascii", "ignore").decode("ascii").lower())


def _read_rows(data: bytes, filename: str) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("O CSV precisa estar codificado em UTF-8.") from exc
        reader = csv.DictReader(StringIO(text))
        if not reader.fieldnames:
            raise ValueError("O CSV precisa ter cabeçalho na primeira linha.")
        headers = [_header_key(header) for header in reader.fieldnames]
        rows = [(line, dict(row)) for line, row in enumerate(reader, start=2)]
        return headers, rows
    if suffix == ".xlsx":
        try:
            with ZipFile(BytesIO(data)) as archive:
                files = archive.infolist()
                if len(files) > 100 or sum(item.file_size for item in files) > 50 * 1024 * 1024:
                    raise ValueError("A planilha XLSX excede os limites de expansão.")
                if any(item.filename.startswith("/") or ".." in Path(item.filename).parts for item in files):
                    raise ValueError("O arquivo XLSX contém um caminho interno inválido.")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("O arquivo XLSX não pôde ser aberto.") from exc
        try:
            from openpyxl import load_workbook

            workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
            sheet = workbook.active
            values = sheet.iter_rows(values_only=True)
            header_row = next(values, None)
            if not header_row:
                workbook.close()
                raise ValueError("A planilha está vazia ou não tem cabeçalho.")
            headers = [_header_key(value) for value in header_row]
            rows = [(line, dict(zip(headers, value, strict=False))) for line, value in enumerate(values, start=2)]
            workbook.close()
            return headers, rows
        except ImportError:
            return _read_xlsx_stdlib(data)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("O arquivo XLSX não pôde ser aberto.") from exc
    raise ValueError("Envie uma planilha CSV ou XLSX.")


def _read_xlsx_stdlib(data: bytes) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    doc_rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    package_rel = "{http://schemas.openxmlformats.org/package/2006/relationships}"
    try:
        with ZipFile(BytesIO(data)) as archive:
            files = archive.infolist()
            if len(files) > 100 or sum(item.file_size for item in files) > 50 * 1024 * 1024:
                raise ValueError("A planilha XLSX excede os limites de expansão.")
            if any(item.filename.startswith("/") or ".." in Path(item.filename).parts for item in files):
                raise ValueError("O arquivo XLSX contém um caminho interno inválido.")
            workbook = ET.fromstring(archive.read("xl/workbook.xml"))
            relationship = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            first_sheet = workbook.find(f"{ns}sheets/{ns}sheet")
            if first_sheet is None:
                raise ValueError("A planilha está vazia ou não tem aba.")
            rel_id = first_sheet.attrib.get(f"{doc_rel}id")
            targets = {node.attrib["Id"]: node.attrib["Target"] for node in relationship.findall(f"{package_rel}Relationship")}
            target = targets.get(str(rel_id))
            if not target:
                raise ValueError("Não foi possível localizar a primeira aba da planilha.")
            sheet_path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target))
            if sheet_path.startswith("../") or sheet_path == "..":
                raise ValueError("O XLSX aponta para uma aba fora do arquivo.")
            shared = []
            if "xl/sharedStrings.xml" in archive.namelist():
                root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                shared = ["".join(text.text or "" for text in item.iter(f"{ns}t")) for item in root.findall(f"{ns}si")]
            sheet = ET.fromstring(archive.read(sheet_path))
            parsed_rows: list[tuple[int, list[Any]]] = []
            for row in sheet.findall(f".//{ns}sheetData/{ns}row"):
                cells: dict[int, Any] = {}
                for cell in row.findall(f"{ns}c"):
                    ref = cell.attrib.get("r", "A1")
                    letters = re.match(r"[A-Z]+", ref.upper())
                    column = 0
                    for letter in letters.group(0) if letters else "A":
                        column = column * 26 + ord(letter) - 64
                    column -= 1
                    cell_type = cell.attrib.get("t")
                    if cell_type == "inlineStr":
                        value = "".join(text.text or "" for text in cell.iter(f"{ns}t"))
                    else:
                        value_node = cell.find(f"{ns}v")
                        value = value_node.text if value_node is not None else None
                        if cell_type == "s" and value is not None:
                            value = shared[int(value)]
                    cells[column] = value
                width = max(cells, default=-1) + 1
                parsed_rows.append((int(row.attrib.get("r", len(parsed_rows) + 1)), [cells.get(column) for column in range(width)]))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("O arquivo XLSX não pôde ser aberto.") from exc
    if not parsed_rows:
        raise ValueError("A planilha está vazia ou não tem cabeçalho.")
    header_row = parsed_rows[0][1]
    headers = [_header_key(value) for value in header_row]
    rows = [(line, dict(zip(headers, values, strict=False))) for line, values in parsed_rows[1:]]
    return headers, rows


def expand_scan_sources(sources: Iterable[tuple[str, bytes]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pages: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    aggregate = 0

    def add_one(name: str, data: bytes) -> None:
        nonlocal aggregate
        suffix = Path(name).suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png"}:
            try:
                with Image.open(BytesIO(data)) as image:
                    if image.format not in {"JPEG", "PNG"}:
                        raise ValueError("O conteúdo não corresponde a JPG/PNG.")
                    if image.width * image.height > 40_000_000:
                        raise ValueError("A imagem excede 40 megapixels.")
            except Exception as exc:
                report.append({"file": name, "state": "rejected", "code": "invalid_image", "message": str(exc)})
                return
            if len(pages) >= MAX_BATCH_PAGES or aggregate + len(data) > MAX_BATCH_BYTES:
                report.append({"file": name, "state": "rejected", "code": "batch_limit", "message": "O lote excede o limite de páginas ou bytes."})
                return
            aggregate += len(data)
            pages.append({"file": name, "page": None, "data": data})
            return

        if suffix == ".pdf" or data.startswith(b"%PDF"):
            try:
                document = pdfium.PdfDocument(BytesIO(data))
                count = len(document)
                if count > MAX_BATCH_PAGES or len(pages) + count > MAX_BATCH_PAGES:
                    report.append({"file": name, "state": "rejected", "code": "page_limit", "message": f"O PDF excede o limite de {MAX_BATCH_PAGES} páginas por lote."})
                    document.close()
                    return
                for index in range(count):
                    try:
                        bitmap = document[index].render(scale=200 / 72).to_pil().convert("RGB")
                        image_buffer = BytesIO()
                        bitmap.save(image_buffer, format="PNG")
                        page_data = image_buffer.getvalue()
                        if aggregate + len(page_data) > MAX_BATCH_BYTES:
                            report.append({"file": name, "page": index + 1, "state": "rejected", "code": "batch_limit", "message": "O lote excede o limite de 100 MB expandidos."})
                            continue
                        aggregate += len(page_data)
                        pages.append({"file": name, "page": index + 1, "data": page_data})
                    except Exception as exc:
                        report.append({"file": name, "page": index + 1, "state": "rejected", "code": "invalid_pdf_page", "message": f"Página não renderizada: {exc}"})
                document.close()
            except Exception as exc:
                report.append({"file": name, "state": "rejected", "code": "invalid_pdf", "message": f"PDF ilegível: {exc}"})
            return
        report.append({"file": name, "state": "rejected", "code": "unsupported_file", "message": "Formato não suportado; use JPG, PNG, PDF ou ZIP."})

    for name, data in sources:
        if len(data) > MAX_BATCH_BYTES:
            report.append({"file": name, "state": "rejected", "code": "file_too_large", "message": "O arquivo excede 100 MB."})
            continue
        if Path(name).suffix.lower() != ".zip":
            add_one(name, data)
            continue
        try:
            with ZipFile(BytesIO(data)) as archive:
                members = [info for info in archive.infolist() if not info.is_dir()]
                if len(members) > MAX_BATCH_ITEMS:
                    raise ValueError(f"O ZIP excede {MAX_BATCH_ITEMS} arquivos.")
                if sum(info.file_size for info in members) > MAX_BATCH_BYTES:
                    raise ValueError("O ZIP expandido excede 100 MB.")
                for info in members:
                    path = Path(info.filename)
                    mode = info.external_attr >> 16
                    if path.is_absolute() or ".." in path.parts or stat.S_ISLNK(mode):
                        report.append({"file": f"{name}:{info.filename}", "state": "rejected", "code": "unsafe_zip_path", "message": "Caminho inseguro no ZIP."})
                        continue
                    try:
                        add_one(f"{name}:{info.filename}", archive.read(info))
                    except Exception as exc:
                        report.append({"file": f"{name}:{info.filename}", "state": "rejected", "code": "zip_member_error", "message": str(exc)})
        except Exception as exc:
            report.append({"file": name, "state": "rejected", "code": "invalid_zip", "message": f"ZIP ilegível: {exc}"})
    return pages, report


def validate_roster(data: bytes, filename: str) -> dict[str, Any]:
    headers, rows = _read_rows(data, filename)
    missing = sorted(REQUIRED_COLUMNS - set(headers))
    if missing:
        raise ValueError(f"Colunas obrigatórias ausentes: {', '.join(missing)}.")
    if len(rows) > MAX_ROSTER_ROWS:
        raise ValueError(f"A planilha excede o limite de {MAX_ROSTER_ROWS} linhas.")

    last_nonempty = max((index for index, (_, row) in enumerate(rows) if any(value not in (None, "") for value in row.values())), default=-1)
    valid: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for index, (line, row) in enumerate(rows):
        values = {_header_key(key): value for key, value in row.items()}
        if index > last_nonempty:
            continue
        if not any(value not in (None, "") for value in values.values()):
            errors.append({"row": line, "code": "empty_row", "message": "A linha está vazia."})
            continue

        name = str(values.get("nome") or "").strip()
        series = str(values.get("serie") or "").strip()
        class_name = str(values.get("turma") or "").strip()
        call_value = values.get("numerochamada")
        registration = str(values.get("matricula") or "").strip() or None
        reasons = []
        if not name:
            reasons.append("Nome obrigatório.")
        elif len(name) > 120:
            reasons.append("Nome excede 120 caracteres.")
        if not series:
            reasons.append("Série obrigatória.")
        elif len(series) > 40:
            reasons.append("Série excede 40 caracteres.")
        if not class_name:
            reasons.append("Turma obrigatória.")
        elif len(class_name) > 80:
            reasons.append("Turma excede 80 caracteres.")
        if registration is not None and len(registration) > 80:
            reasons.append("Matrícula excede 80 caracteres.")
        call_number = None
        try:
            numeric = float(call_value)
            if not numeric.is_integer() or not 0 <= numeric <= 99:
                raise ValueError
            call_number = int(numeric)
        except (TypeError, ValueError):
            reasons.append("Número da chamada precisa ser inteiro entre 0 e 99.")
        if reasons:
            errors.append({"row": line, "code": "invalid_row", "message": " ".join(reasons)})
            continue
        item = {
            "row": line,
            "name": name,
            "series": series,
            "class_name": class_name,
            "call_number": call_number,
            "registration": registration,
        }
        duplicate_key = (series.casefold(), class_name.casefold(), int(call_number))
        seen.setdefault(duplicate_key, []).append(item)
        valid.append(item)

    duplicate_rows: set[int] = set()
    for group in seen.values():
        if len(group) > 1:
            duplicate_rows.update(item["row"] for item in group)
    if duplicate_rows:
        valid = [item for item in valid if item["row"] not in duplicate_rows]
        errors.extend(
            {"row": line, "code": "duplicate_call_number", "message": "Série, turma e número da chamada se repetem na planilha."}
            for line in sorted(duplicate_rows)
        )
    errors.sort(key=lambda item: item["row"])
    return {"total_rows": len(rows), "valid": valid, "errors": errors}


def _layout_for_student(
    row: dict[str, Any], *, exam_id: str, exam_title: str, questions: int, choices: int, sheet_id: str
) -> dict[str, Any]:
    layout = create_layout(question_count=questions, choice_count=choices, title=exam_title)
    layout["header"]["prefill"] = {
        "Nome": row["name"],
        "Série": row["series"],
        "Turma": row["class_name"],
    }
    layout["header"]["attendance_value"] = row["call_number"]
    layout["qr"]["payload"] = {
        "type": "sheet",
        "exam_id": exam_id,
        "layout_id": layout["layout_id"],
        "sheet_id": sheet_id,
    }
    return layout


def render_roster_batch(
    rows: list[dict[str, Any]],
    *,
    output_path: Path,
    output_format: str,
    exam_id: str,
    exam_title: str,
    questions: int,
    choices: int,
    copies_per_a4: int = 1,
    report: list[dict[str, Any]],
    on_progress: Callable[[int], None] | None = None,
) -> None:
    layouts = [
        _layout_for_student(
            row,
            exam_id=exam_id,
            exam_title=exam_title,
            questions=questions,
            choices=choices,
            sheet_id=str(row["sheet_id"]),
        )
        for row in rows
    ]
    if output_format == "pdf":
        render_pdf_pages(layouts, output_path, copies_per_a4=copies_per_a4, on_progress=on_progress)
        return

    with tempfile.TemporaryDirectory(prefix="omr-sheets-") as temporary:
        folder = Path(temporary)
        with ZipFile(output_path, "w", compression=ZIP_DEFLATED) as archive:
            for index, (row, layout) in enumerate(zip(rows, layouts, strict=True), start=1):
                stem = f"linha-{row['row']:04d}-chamada-{int(row['call_number']):02d}"
                pdf_path = folder / f"{stem}.pdf"
                render_pdf(layout, pdf_path)
                if output_format == "pdf_zip":
                    archive.write(pdf_path, arcname=f"folhas/{stem}.pdf")
                elif output_format == "png_zip":
                    document = pdfium.PdfDocument(str(pdf_path))
                    image = document[0].render(scale=300 / 72).to_pil().convert("RGB")
                    document.close()
                    buffer = BytesIO()
                    image.save(buffer, format="PNG", dpi=(300, 300))
                    archive.writestr(f"folhas/{stem}.png", buffer.getvalue())
                else:
                    raise ValueError("Formato de lote desconhecido.")
                if on_progress is not None:
                    on_progress(index)
            archive.writestr("relatorio.json", json.dumps({"items": report}, ensure_ascii=False, indent=2))


def render_pdf_pages(
    layouts: list[dict[str, Any]], output_path: Path, *, copies_per_a4: int = 1, on_progress: Callable[[int], None] | None = None
) -> None:
    if not layouts:
        raise ValueError("A planilha não contém linhas válidas para gerar folhas.")
    first_page = layouts[0]["page"]
    width, height = float(first_page["width_mm"]), float(first_page["height_mm"])
    if copies_per_a4 not in {1, 2, 4, 8, 12}:
        raise ValueError("Use 1, 2, 4, 8 ou 12 folhas por A4.")
    sheet_width, sheet_height = ((height, width) if copies_per_a4 == 8 else (width, height))
    columns, rows = {1: (1, 1), 2: (2, 1), 4: (2, 2), 8: (4, 2), 12: (3, 4)}[copies_per_a4]
    cell_width, cell_height = sheet_width / columns, sheet_height / rows
    scale = min(cell_width / width, cell_height / height)
    canvas = Canvas(str(output_path), pagesize=(sheet_width * mm, sheet_height * mm), pageCompression=1)
    canvas.setTitle("Gabaritos da avaliação")
    canvas.setAuthor("CorretorGabarito")
    for index, layout in enumerate(layouts, start=1):
        canvas.setTitle(str(layout["title"]))
        slot = (index - 1) % copies_per_a4
        row, col = divmod(slot, columns)
        cell_x, cell_y = col * cell_width, sheet_height - (row + 1) * cell_height
        canvas.saveState()
        canvas.translate((cell_x + (cell_width - width * scale) / 2) * mm, (cell_y + (cell_height - height * scale) / 2) * mm)
        canvas.scale(scale, scale)
        _draw_form(canvas, layout)
        canvas.restoreState()
        if slot == copies_per_a4 - 1 or index == len(layouts):
            canvas.showPage()
        if on_progress is not None:
            on_progress(index)
    canvas.save()
