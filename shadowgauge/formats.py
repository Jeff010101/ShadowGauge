"""Read local artifact evidence without running generators, macros or embedded content."""

import base64
import csv
import io
import json
import re
import warnings
import xml.etree.ElementTree as ET
from zipfile import ZipFile


def _image(path, kind):
    from PIL import Image, ImageOps

    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(path) as image:
            if image.format.lower() != {"jpg": "jpeg", "tif": "tiff"}.get(kind, kind):
                raise ValueError("Unexpected image format.")
            width, height = image.size
            image.verify()
        with Image.open(path) as image:
            image.thumbnail((1024, 1024))
            thumb = ImageOps.exif_transpose(image).convert("RGBA")
            thumb.info.clear()
            buffer = io.BytesIO()
            thumb.save(buffer, format="PNG")
    return {
        "width": width,
        "height": height,
        "_preview": base64.b64encode(buffer.getvalue()).decode("ascii"),
    }


def _xml(data):
    if b"<!DOCTYPE" in data.replace(b"\0", b"").upper():
        raise ValueError("DTD is not supported.")
    return ET.fromstring(data)


def _office(path, kind):
    main, tag = {
        "docx": ("word/document.xml", "document"),
        "pptx": ("ppt/presentation.xml", "presentation"),
        "xlsx": ("xl/workbook.xml", "workbook"),
    }[kind]
    with ZipFile(path) as z:
        names = set(z.namelist())
        if len(names) != len(z.infolist()) or not {main, "[Content_Types].xml"} <= names:
            raise ValueError("Missing or ambiguous package parts.")
        # Only parse XML. Do not extract embedded files or follow relationships.
        parts = [i for i in z.infolist() if i.filename.endswith((".xml", ".rels"))]
        if sum(i.file_size for i in parts) > 128 * 1024 * 1024:
            raise ValueError("XML exceeds the local parser budget.")
        count = 0
        for info in parts:
            name = info.filename
            root = _xml(z.read(info))
            if name == main:
                if root.tag.split("}")[-1] != tag:
                    raise ValueError("Unexpected primary document.")
                if kind == "docx":
                    count = sum(e.tag.split("}")[-1] == "p" for e in root.iter())
            if (kind == "pptx" and re.fullmatch(r"ppt/slides/slide\d+\.xml", name)) or (
                kind == "xlsx" and re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)
            ):
                count += 1
        if not count and kind != "docx":
            raise ValueError("No sheets or slides.")
        return {{"docx": "paragraphs", "pptx": "slides", "xlsx": "sheets"}[kind]: count}


def _probe(path, kind):
    if kind in ("png", "gif", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"):
        return _image(path, kind)
    if kind in ("docx", "pptx", "xlsx"):
        return _office(path, kind)
    if kind == "pdf":
        from pypdf import PdfReader

        with path.open("rb") as f:
            reader = PdfReader(f, strict=True)
            if reader.is_encrypted or not len(reader.pages):
                raise ValueError("Unreadable PDF.")
            return {"pages": len(reader.pages)}
    if kind in ("svg", "xml"):
        root = _xml(path.read_bytes())
        if kind == "svg" and root.tag.split("}")[-1] != "svg":
            raise ValueError("Expected SVG.")
        return {"elements": sum(1 for _ in root.iter())}
    if kind == "json":
        with path.open(encoding="utf-8-sig") as f:
            data = json.load(f, parse_constant=_invalid_number)
        return {"root": type(data).__name__}
    if kind in ("csv", "tsv"):
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = csv.reader(f, delimiter="\t" if kind == "tsv" else ",", strict=True)
            return {"rows": sum(1 for _ in rows)}
    return {"check": "bytes_only"}


def _invalid_number(_):
    raise ValueError("Invalid JSON number.")


def inspect_output(path):
    size = path.stat().st_size
    if not size:
        raise ValueError("Empty output.")
    kind = path.suffix.lower()[1:]
    try:
        info = _probe(path, kind)
    except ImportError as exc:
        raise ValueError("Local preview library unavailable.") from exc
    except Exception as exc:
        # Third-party format readers raise many exception types. No parser output
        # or filenames from the host should leak into assessment metrics.
        raise ValueError("Unreadable or unsupported output.") from exc
    return {"format": kind or "binary", "bytes": size, "check": "structure", **info}
