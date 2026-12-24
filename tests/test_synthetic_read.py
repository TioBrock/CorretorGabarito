from __future__ import annotations

import json
import cv2
import numpy as np
import pypdfium2 as pdfium
import tempfile
import unittest
from pathlib import Path

from omr_core.layout import create_layout
from omr_core.read import read_array
from omr_core.render import render_pdf
from omr_core.synthetic import render_synthetic


ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "omr_core/config/thresholds_v1.json").read_text(encoding="utf-8"))


class SyntheticReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.layout = create_layout(question_count=10, choice_count=5)
        self.tempdir = tempfile.TemporaryDirectory()
        self.pdf_path = Path(self.tempdir.name) / "template.pdf"
        render_pdf(self.layout, self.pdf_path)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_reads_blank_and_selected_answers(self) -> None:
        image = render_synthetic(self.layout, {1: "B", 7: "E"}, attendance=42, template_pdf=self.pdf_path)
        result = read_array(image, self.layout, CONFIG)
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("thresholds_not_calibrated", result["review_reasons"])
        self.assertEqual(result["quality"]["state"], "unvalidated")
        self.assertEqual(result["attendance"]["value"], 42)
        self.assertEqual(result["answers"][0]["state"], "marcada")
        self.assertEqual(result["answers"][0]["choice"], "B")
        self.assertEqual(result["answers"][1]["state"], "branco")
        self.assertEqual(result["answers"][6]["choice"], "E")

    def test_reads_under_perspective(self) -> None:
        image = render_synthetic(self.layout, {2: "D"}, attendance=7, perspective=True, template_pdf=self.pdf_path)
        result = read_array(image, self.layout, CONFIG)
        self.assertEqual(result["answers"][1]["state"], "marcada")
        self.assertEqual(result["answers"][1]["choice"], "D")
        self.assertEqual(result["attendance"]["value"], 7)

    def test_multiple_answers_are_not_guessed(self) -> None:
        from omr_core.read import _decide

        result = _decide([0.75, 0.04, 0.68, 0.03, 0.02], list("ABCDE"), CONFIG)
        self.assertEqual(result["state"], "multipla")
        self.assertIsNone(result["choice"])
        self.assertEqual(result["candidates"], ["A", "C"])

    def test_missing_marker_is_rejected(self) -> None:
        from omr_core.detect import OMRError

        image = render_synthetic(self.layout, template_pdf=self.pdf_path)
        image[0:150, 0:150] = 255
        with self.assertRaises(OMRError) as raised:
            read_array(image, self.layout, CONFIG)
        self.assertEqual(raised.exception.code, "markers_missing")

    def test_one_hundred_question_layout_fits_a4(self) -> None:
        layout = create_layout(question_count=100, choice_count=5)
        page = layout["page"]
        self.assertEqual(len(layout["questions"]), 100)
        for question in layout["questions"]:
            for bubble in question["bubbles"]:
                self.assertGreater(bubble["cx_mm"], 0)
                self.assertLess(bubble["cx_mm"], page["width_mm"])
                self.assertGreater(bubble["cy_mm"], 0)
                self.assertLess(bubble["cy_mm"], page["height_mm"])

    def test_question_numbers_continue_down_columns(self) -> None:
        layout = create_layout(question_count=45, choice_count=5)
        questions = layout["questions"]
        first_column = questions[:9]
        second_column = questions[9:18]
        self.assertEqual([question["number"] for question in first_column], list(range(1, 10)))
        self.assertEqual([question["number"] for question in second_column], list(range(10, 19)))
        self.assertTrue(all(question["label_x_mm"] == first_column[0]["label_x_mm"] for question in first_column))
        self.assertTrue(all(first_column[index]["label_y_mm"] < first_column[index + 1]["label_y_mm"] for index in range(8)))
        self.assertGreater(second_column[0]["label_x_mm"], first_column[0]["label_x_mm"])

    def test_a7_profile_scales_every_dimension_proportionally(self) -> None:
        profile = next(item for item in self.layout["print_profiles"] if item["paper_size"] == "A7")
        self.assertAlmostEqual(profile["scale"], 1 / (8**0.5), places=6)
        self.assertAlmostEqual(profile["bubble_diameter_mm"], 4.2 / (8**0.5), places=2)

    def test_a4_eight_up_contains_eight_forms(self) -> None:
        output = Path(self.tempdir.name) / "eight-up.pdf"
        render_pdf(self.layout, output, copies_per_a4=8)
        document = pdfium.PdfDocument(str(output))
        page = document[0]
        width_pt, height_pt = page.get_size()
        self.assertAlmostEqual(width_pt / 72 * 25.4, 297.0, places=1)
        self.assertAlmostEqual(height_pt / 72 * 25.4, 210.0, places=1)
        bitmap = page.render(scale=2.0).to_pil().convert("L")
        image = np.asarray(bitmap)
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        corners, ids, _ = cv2.aruco.ArucoDetector(dictionary).detectMarkers(image)
        self.assertEqual(len(corners), 32)
        self.assertEqual(set(ids.flatten()), {0, 1, 2, 3})
        page.close()
        document.close()

    def test_twelve_up_contains_twelve_forms_and_numbers_are_sequential(self) -> None:
        layout = create_layout(question_count=90, choice_count=5)
        self.assertEqual([item["number"] for item in layout["questions"]], list(range(1, 91)))
        output = Path(self.tempdir.name) / "twelve-up.pdf"
        render_pdf(layout, output, copies_per_a4=12)
        document = pdfium.PdfDocument(str(output))
        page = document[0]
        width_pt, height_pt = page.get_size()
        self.assertAlmostEqual(width_pt / 72 * 25.4, 210.0, places=1)
        self.assertAlmostEqual(height_pt / 72 * 25.4, 297.0, places=1)
        image = np.asarray(page.render(scale=4.0).to_pil().convert("L"))
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        corners, ids, _ = cv2.aruco.ArucoDetector(dictionary).detectMarkers(image)
        self.assertEqual(len(corners), 48)
        self.assertEqual(set(ids.flatten()), {0, 1, 2, 3})
        page.close()
        document.close()

    def test_a7_ninety_question_template_reads_synthetically(self) -> None:
        layout = create_layout(question_count=90, choice_count=5)
        output = Path(self.tempdir.name) / "ninety-a7.pdf"
        render_pdf(layout, output, print_size="A7")
        image = render_synthetic(
            layout, {1: "B", 90: "E"}, attendance=42, pixels_per_mm=12, template_pdf=output
        )
        result = read_array(image, layout, CONFIG)
        self.assertEqual(result["answers"][0]["choice"], "B")
        self.assertEqual(result["answers"][89]["choice"], "E")
        self.assertEqual(result["attendance"]["value"], 42)


if __name__ == "__main__":
    unittest.main()
