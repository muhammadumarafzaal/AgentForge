"""Extracts text from untrusted files.

`parse_file` starts this module as a separate process, which holds no credentials and is killed when
it takes too long. Nothing here may import the settings or the database.
"""

import asyncio
import csv
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from dataclasses import asdict, dataclass

from agentforge.knowledge.chunking import Block, Chunk, chunk_blocks
from agentforge.knowledge.files import DocumentType, FileRejected

TIMEOUT_SECONDS = 60
MAX_PAGES = 1000
MAX_ROWS = 50_000
MAX_CHARACTERS = 5_000_000
MAX_CHUNKS = 5000
_MAX_UNZIPPED_BYTES = 100_000_000
_MAX_ZIP_ENTRIES = 2000
_MAX_MEMORY_BYTES = 1_500_000_000

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class Parsed:
    chunks: list[Chunk]
    page_count: int | None


class _Headings:
    """Keeps the path of headings while a document is read from top to bottom."""

    def __init__(self) -> None:
        self._stack: list[tuple[int, str]] = []

    @property
    def path(self) -> str | None:
        return " > ".join(title for _, title in self._stack)[:500] or None

    def enter(self, level: int, title: str) -> None:
        while self._stack and self._stack[-1][0] >= level:
            self._stack.pop()
        self._stack.append((level, title))


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ["utf-16"]
    else:
        # Windows-1252 is what spreadsheets and older editors write when they do not use UTF-8.
        encodings = ["utf-8-sig", "cp1252"]
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\0" not in text:
            return text
    raise FileRejected("unreadable", "The text encoding was not recognised. Save it as UTF-8.")


def _paragraphs(text: str) -> Iterator[str]:
    for part in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        if part.strip():
            yield part.strip()


def _text(data: bytes) -> Iterator[Block]:
    for paragraph in _paragraphs(_decode(data)):
        yield Block(paragraph)


def _markdown(data: bytes) -> Iterator[Block]:
    headings = _Headings()
    lines: list[str] = []
    fence: str | None = None

    def flush() -> Iterator[Block]:
        for paragraph in _paragraphs("\n".join(lines)):
            yield Block(paragraph, section=headings.path)
        lines.clear()

    for line in _decode(data).splitlines():
        if match := _FENCE.match(line):
            fence = match[1] if fence is None else None if fence == match[1] else fence
        # A line that starts with # inside a code block is a comment, not a heading.
        heading = _HEADING.match(line) if fence is None else None
        if heading is None:
            lines.append(line)
            continue
        yield from flush()
        headings.enter(len(heading[1]), heading[2])
        yield Block(heading[2], section=headings.path, heading=True)
    yield from flush()


def _csv(data: bytes) -> Iterator[Block]:
    text = _decode(data)
    try:
        dialect: type[csv.Dialect] = csv.Sniffer().sniff(text[:10_000], ",;\t|")
    except csv.Error:
        dialect = csv.excel
    csv.field_size_limit(1_000_000)
    header: list[str] | None = None
    try:
        for number, row in enumerate(csv.reader(io.StringIO(text, newline=""), dialect), start=1):
            if number > MAX_ROWS:
                raise FileRejected("too_large", f"A CSV file can have at most {MAX_ROWS:,} rows.")
            if not any(cell.strip() for cell in row):
                continue
            if header is None:
                header = [cell.strip() for cell in row]
                continue
            names = [*header, *(f"Column {i + 1}" for i in range(len(header), len(row)))]
            cells = zip(names, row, strict=False)
            yield Block("; ".join(f"{k}: {v.strip()}" for k, v in cells if v.strip()), row=number)
    except csv.Error:
        raise FileRejected("unreadable", "This CSV file could not be read.") from None


def _pdf(data: bytes) -> tuple[Iterator[Block], int]:
    from pypdf import PasswordType, PdfReader
    from pypdf.errors import PyPdfError

    broken = FileRejected("unreadable", "This PDF is damaged and could not be read.")
    try:
        reader = PdfReader(io.BytesIO(data))
        # Many PDFs are encrypted with an empty password, which only restricts printing.
        if reader.is_encrypted and reader.decrypt("") is PasswordType.NOT_DECRYPTED:
            raise FileRejected("encrypted", "This PDF is password-protected. Remove the password.")
        count = len(reader.pages)
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise broken from None
    if count > MAX_PAGES:
        raise FileRejected(
            "too_large", f"This PDF has {count:,} pages. The limit is {MAX_PAGES:,}."
        )

    def read() -> Iterator[Block]:
        for number in range(count):
            try:
                text = reader.pages[number].extract_text()
            except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                raise broken from None
            for paragraph in _paragraphs(text):
                yield Block(paragraph, page=number + 1)

    return read(), count


def _check_archive(data: bytes) -> None:
    """Reject zip bombs before anything is unpacked, and document types that can define entities."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        # zipfile never unpacks more than the size an entry declares.
        if (
            len(entries) > _MAX_ZIP_ENTRIES
            or sum(entry.file_size for entry in entries) > _MAX_UNZIPPED_BYTES
        ):
            raise FileRejected("too_large", "This document is too large when unpacked.")
        if any(entry.flag_bits & 1 for entry in entries):
            raise FileRejected("encrypted", "This document is password-protected.")
        if "word/document.xml" not in archive.namelist():
            raise FileRejected("type_mismatch", "This file is not a Word document.")
        for entry in entries:
            if entry.filename.lower().endswith((".xml", ".rels")):
                # Office never writes a DOCTYPE. Removing zero bytes covers UTF-16 as well.
                content = archive.read(entry).replace(b"\0", b"").upper()
                if b"<!DOCTYPE" in content or b"<!ENTITY" in content:
                    raise FileRejected("unsafe", "This document contains XML that is not allowed.")


def _docx(data: bytes) -> Iterator[Block]:
    from docx import Document
    from docx.table import Table
    from lxml.etree import LxmlError

    headings = _Headings()
    try:
        _check_archive(data)
        for item in Document(io.BytesIO(data)).iter_inner_content():
            if isinstance(item, Table):
                rows = (" | ".join(cell.text.strip() for cell in row.cells) for row in item.rows)
                if text := "\n".join(row for row in rows if row.strip(" |")):
                    yield Block(text, section=headings.path)
            elif text := item.text.strip():
                style = (item.style.name if item.style else None) or ""
                level = re.fullmatch(r"Heading ([1-9])", style)
                if level or style == "Title":
                    headings.enter(int(level[1]) if level else 0, text)
                    yield Block(text, section=headings.path, heading=True)
                else:
                    yield Block(text, section=headings.path)
    except (zipfile.BadZipFile, LxmlError, KeyError, ValueError, AttributeError, OSError):
        raise FileRejected(
            "unreadable", "This Word document is damaged and could not be read."
        ) from None


def _limited(blocks: Iterator[Block]) -> Iterator[Block]:
    total = 0
    for block in blocks:
        total += len(block.text)
        if total > MAX_CHARACTERS:
            raise FileRejected("too_large", "This document contains too much text.")
        # PostgreSQL text cannot hold a zero byte, and lone surrogates cannot be encoded.
        clean = block.text.replace("\0", "").encode("utf-8", "replace").decode()
        if clean.strip():
            yield Block(clean, block.page, block.section, block.heading, block.row)


def parse(kind: DocumentType, data: bytes, size: int, overlap: int) -> Parsed:
    pages: int | None = None
    if kind is DocumentType.PDF:
        blocks, pages = _pdf(data)
    else:
        readers = {
            DocumentType.DOCX: _docx,
            DocumentType.MARKDOWN: _markdown,
            DocumentType.CSV: _csv,
            DocumentType.TEXT: _text,
        }
        blocks = readers[kind](data)
    chunks: list[Chunk] = []
    for chunk in chunk_blocks(_limited(blocks), size, overlap):
        if len(chunks) == MAX_CHUNKS:
            raise FileRejected(
                "too_large", f"This document has more than {MAX_CHUNKS:,} passages. Split it up."
            )
        chunks.append(chunk)
    if not chunks:
        hint = " Scanned pages need text recognition, which is not supported." if pages else ""
        raise FileRejected("no_text", f"No text was found in this file.{hint}")
    return Parsed(chunks, pages)


def _parse_in_subprocess(kind: DocumentType, data: bytes, size: int, overlap: int) -> Parsed:
    # Only what Python needs to start. The worker's environment holds database credentials.
    environment = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH")}
    try:
        process = subprocess.run(  # noqa: S603 - fixed command, the file arrives on stdin
            [sys.executable, "-I", "-m", __name__, kind, str(size), str(overlap)],
            input=data,
            capture_output=True,
            env=environment,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise FileRejected(
            "parse_timeout", f"Reading this file took longer than {TIMEOUT_SECONDS} seconds."
        ) from None
    if process.returncode != 0:
        raise FileRejected("unreadable", "This file could not be read.")
    result = json.loads(process.stdout)
    if "error" in result:
        raise FileRejected(*result["error"])
    return Parsed([Chunk(**chunk) for chunk in result["chunks"]], result["page_count"])


async def parse_file(kind: DocumentType, data: bytes, size: int, overlap: int) -> Parsed:
    """Raises FileRejected when the file cannot be read."""
    return await asyncio.to_thread(_parse_in_subprocess, kind, data, size, overlap)


def _limit_resources() -> None:
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (_MAX_MEMORY_BYTES, _MAX_MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (TIMEOUT_SECONDS, TIMEOUT_SECONDS))


def _main() -> None:
    _limit_resources()
    kind, size, overlap = sys.argv[1:]
    try:
        parsed = parse(DocumentType(kind), sys.stdin.buffer.read(), int(size), int(overlap))
        result: dict = asdict(parsed)
    except FileRejected as exc:
        result = {"error": [exc.code, exc.message]}
    sys.stdout.buffer.write(json.dumps(result).encode())


if __name__ == "__main__":
    _main()
