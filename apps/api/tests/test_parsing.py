import io
import re
import time
import zipfile
from itertools import pairwise

import pytest

from agentforge.knowledge import parsing
from agentforge.knowledge.chunking import Block, chunk_blocks, estimate_tokens
from agentforge.knowledge.files import DocumentType, FileRejected, detect_type
from agentforge.knowledge.parsing import parse, parse_file
from tests.files import docx, pdf, rezip


async def read(kind: str, data: bytes, size: int = 400, overlap: int = 60):
    return await parse_file(DocumentType(kind), data, size, overlap)


async def rejected(kind: str, data: bytes) -> str:
    with pytest.raises(FileRejected) as caught:
        await read(kind, data)
    return caught.value.code


async def test_pdf_keeps_page_numbers():
    parsed = await read("pdf", pdf("Shipping takes three days.", "Refunds take five days."))
    assert parsed.page_count == 2
    assert [(c.page, c.content) for c in parsed.chunks] == [
        (1, "Shipping takes three days."),
        # The end of the page before is repeated, so a sentence across pages is found whole.
        (2, "Shipping takes three days.\n\nRefunds take five days."),
    ]


async def test_docx_keeps_headings_and_tables():
    chunks = (await read("docx", docx())).chunks
    assert [c.section for c in chunks] == ["Refund policy", "Refund policy > Exceptions"]
    assert "within 30 days" in chunks[0].content
    assert "Europe | 45" in chunks[1].content


async def test_markdown_ignores_comments_in_code_blocks():
    source = b"# Setup\n\nRun this:\n\n```\n# not a heading\nmake\n```\n\n## Notes\n\nDone."
    chunks = (await read("md", source)).chunks
    assert [c.section for c in chunks] == ["Setup", "Setup > Notes"]
    assert "# not a heading" in chunks[0].content


async def test_csv_repeats_the_header_and_cites_rows():
    rows = "".join(f"Item {n};{n}\n" for n in range(1, 40))
    chunks = (await read("csv", f"Name;Price\n{rows}".encode(), size=100, overlap=0)).chunks
    assert chunks[0].content.startswith("Name: Item 1; Price: 1\nName: Item 2; Price: 2")
    assert chunks[0].section == "Rows 2 to 17"
    assert sum(c.content.count("Name: ") for c in chunks) == 39


@pytest.mark.parametrize(
    "data", ["Café".encode(), "Café".encode("cp1252"), "Café".encode("utf-16")]
)
async def test_text_encodings(data):
    assert (await read("txt", data)).chunks[0].content == "Café"


@pytest.mark.parametrize(
    ("kind", "data", "code"),
    [
        ("pdf", b"%PDF-1.7\nnot really a pdf", "unreadable"),
        ("pdf", pdf("Secret plans", password="hunter2"), "encrypted"),
        ("pdf", pdf(""), "no_text"),
        ("docx", b"PK\x03\x04 broken", "unreadable"),
        ("docx", docx()[:2000], "unreadable"),
        ("txt", b" \n\t\n ", "no_text"),
        ("csv", b"Name,Price\n", "no_text"),
    ],
)
async def test_unusable_files_fail_with_a_reason(kind, data, code):
    assert await rejected(kind, data) == code


async def test_zip_that_is_not_a_word_document_is_rejected():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("xl/workbook.xml", "<workbook/>")
    assert await rejected("docx", out.getvalue()) == "type_mismatch"


async def test_zip_bomb_is_rejected_without_unpacking():
    bomb = rezip(docx(), word__media__big_dot_bin=b"\0" * 120_000_000)
    assert len(bomb) < 1_000_000
    assert await rejected("docx", bomb) == "too_large"


_ENTITIES = """<?xml version="1.0"?><!DOCTYPE d [{}]>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:body><w:p><w:r><w:t>&x;</w:t></w:r></w:p></w:body></w:document>"""


@pytest.mark.parametrize(
    "declaration",
    [
        '<!ENTITY x SYSTEM "file:///etc/passwd">',
        '<!ENTITY x SYSTEM "http://169.254.169.254/latest/meta-data">',
        '<!ENTITY a "aaaaaaaaaa"><!ENTITY x "&a;&a;&a;&a;&a;&a;&a;&a;">',
    ],
)
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
async def test_xml_entities_are_rejected(declaration, encoding):
    part = _ENTITIES.format(declaration).encode(encoding)
    assert await rejected("docx", rezip(docx(), word__document_dot_xml=part)) == "unsafe"


def test_limits_on_pages_rows_text_and_passages(monkeypatch):
    def code(kind, data):
        with pytest.raises(FileRejected) as caught:
            parse(DocumentType(kind), data, 50, 0)
        return caught.value.code

    monkeypatch.setattr(parsing, "MAX_PAGES", 1)
    assert code("pdf", pdf("One", "Two")) == "too_large"
    monkeypatch.setattr(parsing, "MAX_ROWS", 2)
    assert code("csv", b"a\n1\n2\n3\n") == "too_large"
    monkeypatch.setattr(parsing, "MAX_CHUNKS", 1)
    assert code("txt", b"word " * 200) == "too_large"
    monkeypatch.setattr(parsing, "MAX_CHARACTERS", 10)
    assert code("txt", b"more than ten characters") == "too_large"


async def test_a_file_that_takes_too_long_is_killed(monkeypatch):
    monkeypatch.setattr(parsing, "TIMEOUT_SECONDS", 0.05)
    started = time.perf_counter()
    assert await rejected("txt", b"Hello") == "parse_timeout"
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    ("name", "head", "result"),
    [
        ("a.pdf", b"%PDF-1.7", "pdf"),
        ("A.PDF", b"junk\n%PDF-1.7", "pdf"),
        ("a.docx", b"PK\x03\x04", "docx"),
        ("notes.markdown", b"# Hi", "md"),
        ("a.txt", "Ünïcode".encode("utf-16"), "txt"),
        ("a.txt", b"%PDF-1.7", "type_mismatch"),
        ("a.pdf", b"Just text", "type_mismatch"),
        ("a.csv", b"PK\x03\x04", "type_mismatch"),
        ("a.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "type_mismatch"),
        ("a.txt", b"MZ\x90\0\x03", "type_mismatch"),
        ("a.exe", b"MZ", "unsupported_type"),
        ("pdf", b"%PDF-1.7", "unsupported_type"),
        ("a.txt", b"", "empty_file"),
    ],
)
def test_type_comes_from_content_and_must_match_the_name(name, head, result):
    try:
        assert detect_type(name, head) == result
    except FileRejected as exc:
        assert exc.code == result


class TestChunking:
    def test_long_text_is_split_at_sentences_within_the_size_and_overlaps(self):
        text = " ".join(f"Sentence number {n} ends here." for n in range(100))
        chunks = list(chunk_blocks([Block(text)], 100, 20))
        assert all(c.token_count <= 100 for c in chunks)
        for before, after in pairwise(chunks):
            carried = after.content.split("\n\n")[0]
            assert before.content.endswith(carried)
            assert 0 < estimate_tokens(carried) <= 20
        numbers = [n for c in chunks for n in re.findall(r"number (\d+) ends", c.content)]
        assert sorted(set(map(int, numbers))) == list(range(100))

    def test_text_without_spaces_is_still_split(self):
        chunks = list(chunk_blocks([Block("漢" * 1000)], 100, 0))
        assert "".join(c.content for c in chunks) == "漢" * 1000
        assert all(c.token_count <= 100 for c in chunks)

    def test_sections_are_never_mixed_and_nothing_overlaps_between_them(self):
        chunks = list(
            chunk_blocks([Block("One.", section="A"), Block("Two.", section="B")], 100, 20)
        )
        assert [(c.section, c.content) for c in chunks] == [("A", "One."), ("B", "Two.")]

    def test_a_heading_stays_with_the_text_below_it(self):
        blocks = [
            Block("Guide", section="Guide", heading=True),
            Block("Install", section="Guide > Install", heading=True),
            Block("Run the installer.", section="Guide > Install"),
        ]
        (chunk,) = chunk_blocks(blocks, 100, 20)
        assert chunk.section == "Guide > Install"
        assert chunk.content == "Guide\n\nInstall\n\nRun the installer."

    def test_short_paragraphs_share_a_passage(self):
        (chunk,) = chunk_blocks([Block("One."), Block("Two.")], 100, 20)
        assert chunk.content == "One.\n\nTwo."
