from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from zipfile import ZipFile

from shadowgauge.formats import inspect_output


class OutputTest(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def test_structure_and_unknown_types(self):
        for name, data, key, expected in (
            ("s.svg", "<svg><g/></svg>", "elements", 2),
            ("d.json", "[]", "root", "list"),
            ("x.csv", "a,b\n1,2", "rows", 2),
            ("x.bin", "abc", "check", "bytes_only"),
        ):
            p = self.folder / name
            p.write_text(data, encoding="utf8")
            self.assertEqual(inspect_output(p)[key], expected)

    def test_bad_outputs(self):
        for name, data in (
            ("x.png", "broken"),
            ("y.svg", "<!DOCTYPE x><svg/>"),
            ("doc.docx", "text"),
            ("q.json", "NaN"),
            ("y.pdf", "bad"),
            ("w.csv", ""),
            ("s.svg", "<x/>"),
        ):
            p = self.folder / name
            p.write_text(data, encoding="utf8")
            with self.assertRaises(ValueError):
                inspect_output(p)

    def test_office(self):
        for kind, main, xml, part, key in (
            (
                "docx",
                "word/document.xml",
                "<document><p/></document>",
                None,
                "paragraphs",
            ),
            (
                "pptx",
                "ppt/presentation.xml",
                "<presentation/>",
                "ppt/slides/slide1.xml",
                "slides",
            ),
            (
                "xlsx",
                "xl/workbook.xml",
                "<workbook/>",
                "xl/worksheets/sheet1.xml",
                "sheets",
            ),
        ):
            p = self.folder / ("fixture." + kind)
            with ZipFile(p, "w") as doc:
                doc.writestr("[Content_Types].xml", "<Types/>")
                doc.writestr(main, xml)
                if part:
                    doc.writestr(part, "<part/>")
            self.assertEqual(inspect_output(p)[key], 1)

    @skipUnless(find_spec("pypdf"), "pypdf optional")
    def test_pdf(self):
        from pypdf import PdfWriter

        p = self.folder / "page.pdf"
        doc = PdfWriter()
        doc.add_blank_page(300, 200)
        with p.open("wb") as f:
            doc.write(f)
        self.assertEqual(inspect_output(p)["pages"], 1)
