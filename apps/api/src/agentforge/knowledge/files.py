"""Decides what an uploaded file is from its first bytes. The name has to agree with them."""

from enum import StrEnum
from pathlib import PurePath


class DocumentType(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    MARKDOWN = "md"
    CSV = "csv"
    TEXT = "txt"


_EXTENSIONS = {
    ".pdf": DocumentType.PDF,
    ".docx": DocumentType.DOCX,
    ".md": DocumentType.MARKDOWN,
    ".markdown": DocumentType.MARKDOWN,
    ".csv": DocumentType.CSV,
    ".txt": DocumentType.TEXT,
}
# Bytes the caller should pass to detect_type.
HEAD_BYTES = 4096


class FileRejected(Exception):
    """A problem with a file, with a message that is safe to show to the person who uploaded it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _content(head: bytes) -> str:
    if head.startswith(b"%PDF-"):
        return "a PDF"
    if head.startswith(b"PK\x03\x04"):
        return "a Word document or another zip archive"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "an old or password-protected Office document"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "text"
    if b"\0" in head or any(byte < 32 and byte not in b"\t\n\r\f\x1b" for byte in head):
        return "binary data"
    return "text"


_EXPECTED = {
    DocumentType.PDF: "a PDF",
    DocumentType.DOCX: "a Word document or another zip archive",
}


def detect_type(name: str, head: bytes) -> DocumentType:
    extension = PurePath(name).suffix.lower()
    kind = _EXTENSIONS.get(extension)
    if kind is None:
        raise FileRejected("unsupported_type", "Upload a PDF, DOCX, MD, TXT or CSV file.")
    if not head:
        raise FileRejected("empty_file", "This file is empty.")
    if kind is DocumentType.PDF and b"%PDF-" in head[:1024]:
        # Readers accept a header anywhere in the first kilobyte.
        return kind
    actual = _content(head)
    if actual != _EXPECTED.get(kind, "text"):
        raise FileRejected(
            "type_mismatch", f"This file is named {extension}, but it contains {actual}."
        )
    return kind
