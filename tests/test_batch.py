from __future__ import annotations

from io import BytesIO
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from omr_api.batch import _read_xlsx_stdlib, expand_scan_sources, validate_roster


class BatchTests(unittest.TestCase):
    def test_csv_validation_rejects_both_duplicate_rows(self) -> None:
        source = (
            "nome,série,turma,número_chamada,m matrícula\n"
            "Ana Silva,7º,7A,1,A1\n"
            "Ana Silva,7º,7A,1,A2\n"
            "João Lima,7º,7A,2,J2\n"
        ).encode("utf-8")
        result = validate_roster(source, "lista.csv")
        self.assertEqual([row["call_number"] for row in result["valid"]], [2])
        self.assertEqual([item["row"] for item in result["errors"] if item["code"] == "duplicate_call_number"], [2, 3])

    def test_standard_library_xlsx_reader_reads_inline_strings(self) -> None:
        main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
        package = "{http://schemas.openxmlformats.org/package/2006/relationships}"
        workbook_xml = (
            f'<workbook xmlns="{main[1:-1]}" xmlns:r="{rel[1:-1]}"><sheets><sheet name="Alunos" sheetId="1" r:id="rId1"/></sheets></workbook>'
        )
        relationships_xml = (
            f'<Relationships xmlns="{package[1:-1]}"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>'
        )
        sheet_xml = (
            f'<worksheet xmlns="{main[1:-1]}"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>nome</t></is></c><c r="B1" t="inlineStr"><is><t>serie</t></is></c><c r="C1" t="inlineStr"><is><t>turma</t></is></c><c r="D1" t="inlineStr"><is><t>numero_chamada</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>Ana Silva</t></is></c><c r="B2" t="inlineStr"><is><t>7º</t></is></c><c r="C2" t="inlineStr"><is><t>7A</t></is></c><c r="D2"><v>1</v></c></row>'
            '</sheetData></worksheet>'
        )
        buffer = BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("xl/workbook.xml", workbook_xml)
            archive.writestr("xl/_rels/workbook.xml.rels", relationships_xml)
            archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        headers, rows = _read_xlsx_stdlib(buffer.getvalue())
        self.assertEqual(headers[:4], ["nome", "serie", "turma", "numerochamada"])
        self.assertEqual(rows[0][1]["nome"], "Ana Silva")
        self.assertEqual(rows[0][1]["numerochamada"], "1")

    def test_zip_scan_expansion_reports_bad_file_without_losing_image(self) -> None:
        from PIL import Image

        image_buffer = BytesIO()
        Image.new("RGB", (10, 10), "white").save(image_buffer, format="PNG")
        archive_buffer = BytesIO()
        with ZipFile(archive_buffer, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("scans/folha.png", image_buffer.getvalue())
            archive.writestr("scans/readme.txt", b"unsupported")
        pages, report = expand_scan_sources([("turma.zip", archive_buffer.getvalue())])
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0]["file"], "turma.zip:scans/folha.png")
        self.assertEqual(report[0]["state"], "rejected")


if __name__ == "__main__":
    unittest.main()
