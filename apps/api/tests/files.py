"""Builds small documents of every supported type, including damaged and hostile ones."""

import io
import zipfile

from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


def pdf(*pages: str, password: str | None = None) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for text in pages:
        page = writer.add_blank_page(612, 792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    if password:
        writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def docx() -> bytes:
    document = Document()
    document.add_heading("Refund policy", 1)
    document.add_paragraph("Customers can return items within 30 days.")
    document.add_heading("Exceptions", 2)
    document.add_paragraph("Gift cards are final sale.")
    table = document.add_table(rows=2, cols=2)
    for row, values in zip(table.rows, [("Region", "Days"), ("Europe", "45")], strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def rezip(data: bytes, **replaced: bytes) -> bytes:
    """Rewrite parts of a DOCX file. Names use __ for / and _dot_ for a dot."""
    names = {k.replace("__", "/").replace("_dot_", "."): v for k, v in replaced.items()}
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for entry in source.infolist():
            if entry.filename not in names:
                target.writestr(entry, source.read(entry))
        for name, content in names.items():
            target.writestr(name, content)
    return out.getvalue()
