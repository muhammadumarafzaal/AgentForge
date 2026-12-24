"""Splits a document into passages that keep their page or section, for retrieval and citations."""

import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

# Also covers the full stops of Chinese, Arabic and Urdu.
_SENTENCE_END = r"(?<=[.!?\u3002\u061f\u06d4])\s+|\n+"


@dataclass(frozen=True)
class Block:
    """A paragraph, heading, table or row, in reading order."""

    text: str
    page: int | None = None
    # The path of headings above this block, for example "Refunds > Exceptions".
    section: str | None = None
    heading: bool = False
    row: int | None = None


@dataclass(frozen=True)
class Chunk:
    content: str
    page: int | None
    section: str | None
    token_count: int


def estimate_tokens(text: str) -> int:
    """About four bytes per token. Tokenizers differ, so this is only used for budgets."""
    return math.ceil(len(text.encode()) / 4)


def _split(text: str, limit: int) -> Iterator[str]:
    """Break text that is too long at sentences, then at words, then anywhere."""
    if estimate_tokens(text) <= limit:
        yield text
        return
    for pattern in (_SENTENCE_END, r"\s+"):
        parts = [part for part in re.split(pattern, text) if part]
        if len(parts) > 1:
            current = ""
            for part in parts:
                joined = f"{current} {part}" if current else part
                if current and estimate_tokens(joined) > limit:
                    yield from _split(current, limit)
                    joined = part
                current = joined
            yield from _split(current, limit)
            return
    # A character takes at most four bytes, so this many always fit.
    for start in range(0, len(text), limit):
        yield text[start : start + limit]


def _tail(text: str, tokens: int) -> str:
    """The last words of a passage, up to a number of tokens."""
    kept: list[str] = []
    size = 0
    for word in reversed(text.split()):
        size += len(word.encode()) + 1
        if size > tokens * 4:
            break
        kept.append(word)
    return " ".join(reversed(kept))


@dataclass
class _Buffer:
    texts: list[str] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)

    def chunk(self) -> Chunk:
        # Overlap comes from the previous passage, so the first own block gives the location.
        first, last = self.blocks[0], self.blocks[-1]
        section = last.section
        if first.row is not None:
            same = first.row == last.row
            section = f"Row {first.row}" if same else f"Rows {first.row} to {last.row}"
        content = "\n\n".join(self.texts) if first.row is None else "\n".join(self.texts)
        return Chunk(content, first.page, section, estimate_tokens(content))


def chunk_blocks(blocks: Iterable[Block], size: int, overlap: int) -> Iterator[Chunk]:
    """A passage never mixes sections. Within one, it carries over the end of the passage before."""
    buffer = _Buffer()
    for block in blocks:
        # A heading without text of its own stays with the section that follows it.
        only_headings = all(b.heading for b in buffer.blocks)
        if buffer.blocks and block.section != buffer.blocks[-1].section and not only_headings:
            yield buffer.chunk()
            buffer = _Buffer()
        # Leaves room for the overlap, so a passage stays within its size.
        for text in _split(block.text, size - overlap):
            page_changed = bool(buffer.blocks) and block.page != buffer.blocks[-1].page
            full = estimate_tokens("\n\n".join([*buffer.texts, text])) > size
            if buffer.blocks and (page_changed or full):
                chunk = buffer.chunk()
                yield chunk
                carried = _tail(chunk.content, overlap) if block.row is None else ""
                buffer = _Buffer([carried] if carried else [])
            buffer.texts.append(text)
            buffer.blocks.append(block)
    if buffer.blocks:
        yield buffer.chunk()
