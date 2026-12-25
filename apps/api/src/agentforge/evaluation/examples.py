"""Examples of a dataset, and the files they are imported from and exported to."""

import csv
import io
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    model_validator,
)

MAX_EXAMPLES = 1000
MAX_FILE_BYTES = 5_000_000
_MAX_REPORTED_ERRORS = 100
# For the expected tools and the metadata of one example.
_MAX_JSON = 50_000

LongText = Annotated[str, StringConstraints(min_length=1, max_length=100_000)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Source = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class ExpectedTool(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    # Left out when any arguments are fine.
    arguments: dict[str, JsonValue] | None = None


def _leaves(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        yield from value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _storable(value: Any) -> bool:
    """PostgreSQL stores no null characters, halves of a character pair, or infinite numbers."""
    if isinstance(value, str):
        return "\0" not in value and value == value.encode("utf-8", "ignore").decode()
    return not isinstance(value, float) or math.isfinite(value)


class Example(BaseModel):
    """Leaving an expectation out is different from expecting nothing: an empty list of tools means
    that the agent should use none."""

    model_config = ConfigDict(extra="forbid")

    input: LongText
    expected_output: LongText | None = None
    expected_tools: list[ExpectedTool] | None = Field(default=None, max_length=50)
    expected_sources: list[Source] | None = Field(default=None, max_length=50)
    tags: list[Tag] = Field(default=[], max_length=20)
    metadata: dict[str, JsonValue] = Field(default={}, max_length=50)

    @model_validator(mode="after")
    def _check(self) -> "Example":
        if not self.input.strip():
            raise ValueError("The input is empty")
        values = self.model_dump()
        if not all(map(_storable, _leaves(values))):
            raise ValueError("The example contains characters or numbers that cannot be stored")
        if len(json.dumps([values["expected_tools"], values["metadata"]])) > _MAX_JSON:
            raise ValueError("The expected tools and metadata are too long")
        return self


COLUMNS = tuple(Example.model_fields)


class FileFormat(StrEnum):
    CSV = "csv"
    JSON = "json"
    JSONL = "jsonl"


MEDIA_TYPES = {
    FileFormat.CSV: "text/csv; charset=utf-8",
    FileFormat.JSON: "application/json",
    FileFormat.JSONL: "application/jsonl",
}


class ImportRejected(Exception):
    """A problem with the file as a whole, with a message that is safe to show."""


@dataclass(frozen=True)
class RowError:
    # The row of a spreadsheet, the line of a JSONL file, or the position in a JSON list.
    row: int
    field: str | None
    message: str


@dataclass(frozen=True)
class Parsed:
    examples: list[Example]
    # The first problems. `invalid_rows` counts all rows that have one.
    errors: list[RowError]
    invalid_rows: int


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not a JSON value")


def _load(text: str) -> Any:
    """Raises ValueError for anything that is not valid JSON."""
    try:
        return json.loads(text, parse_constant=_refuse_constant)
    except RecursionError:
        raise ValueError("The JSON is nested too deeply") from None


# Spreadsheets run a cell that starts with one of these as a formula. An apostrophe in front stops
# that. The apostrophes are counted, so an export can be imported again without a difference.
_FORMULA = "=+\\-@\t\r\n\uff1d\uff0b\uff0d\uff20"
_NEEDS_GUARD = re.compile(f"'*[{_FORMULA}]")
_GUARDED = re.compile(f"'+[{_FORMULA}]")


def _guard(value: Any) -> Any:
    return f"'{value}" if isinstance(value, str) and _NEEDS_GUARD.match(value) else value


def write_csv(columns: list[str], rows: list[dict[str, Any]]) -> str:
    """Lists and objects become JSON, and None an empty cell."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([_guard(column) for column in columns])
    for row in rows:
        cells = [row.get(column) for column in columns]
        writer.writerow(
            _guard(json.dumps(cell, ensure_ascii=False) if isinstance(cell, list | dict) else cell)
            for cell in cells
        )
    return out.getvalue()


def write_file(format: FileFormat, columns: list[str], rows: list[dict[str, Any]]) -> str:
    if format is FileFormat.CSV:
        return write_csv(columns, rows)
    if format is FileFormat.JSON:
        return json.dumps(rows, ensure_ascii=False, indent=2)
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def _csv_cell(column: str, cell: str) -> Any:
    if _GUARDED.match(cell):
        cell = cell[1:]
    if column in ("input", "expected_output"):
        return cell
    if column in ("tags", "expected_sources") and not cell.lstrip().startswith("["):
        return [part for part in map(str.strip, cell.split(";")) if part]
    try:
        return _load(cell)
    except ValueError:
        raise ValueError("This is not valid JSON") from None


def _csv_rows(text: str) -> Iterator[tuple[int, dict[str, str]]]:
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = [name.strip() for name in next(reader, [])]
        if unknown := sorted(set(header) - set(COLUMNS)):
            raise ImportRejected(
                f"Unknown column {unknown[0]!r}. The first row has to name the columns: "
                f"{', '.join(COLUMNS)}."
            )
        if "input" not in header or len(set(header)) != len(header):
            raise ImportRejected("The first row has to name each column once, with one 'input'.")
        for number, cells in enumerate(reader, 2):
            if any(cells):
                yield number, dict(zip(header, cells, strict=False))
    except csv.Error as exc:
        raise ImportRejected(f"The CSV file cannot be read: {exc}.") from None


def _raw_rows(text: str, format: FileFormat) -> Iterator[tuple[int, Any]]:
    """Every row with its number. A row that cannot be read is the ValueError that says why."""
    if format is FileFormat.CSV:
        for number, cells in _csv_rows(text):
            row: dict[str, Any] = {}
            for column, cell in cells.items():
                # An empty cell means that nothing was given.
                if cell.strip():
                    try:
                        row[column] = _csv_cell(column, cell)
                    except ValueError as exc:
                        row[column] = exc
            yield number, row
    elif format is FileFormat.JSONL:
        for number, line in enumerate(text.split("\n"), 1):
            if line.strip():
                try:
                    yield number, _load(line)
                except ValueError:
                    yield number, ValueError("This line is not valid JSON")
    else:
        try:
            items = _load(text)
        except ValueError as exc:
            raise ImportRejected(f"The file is not valid JSON: {exc}.") from None
        if not isinstance(items, list):
            raise ImportRejected("The JSON file has to contain a list of examples.")
        yield from enumerate(items, 1)


def _problems(number: int, row: Any) -> list[RowError]:
    if isinstance(row, ValueError):
        return [RowError(number, None, str(row))]
    if not isinstance(row, dict):
        return [RowError(number, None, "An example has to be a JSON object")]
    return [RowError(number, k, str(v)) for k, v in row.items() if isinstance(v, ValueError)]


def _validation_errors(number: int, exc: ValidationError) -> list[RowError]:
    return [
        RowError(
            number,
            ".".join(map(str, error["loc"])) or None,
            error["msg"].removeprefix("Value error, "),
        )
        for error in exc.errors(include_url=False, include_input=False)
    ]


def parse_file(data: bytes, format: FileFormat) -> Parsed:
    """Read every row, and report the ones that are not usable instead of stopping at the first."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRejected("The file is not UTF-8 text.") from None
    examples: list[Example] = []
    errors: list[RowError] = []
    invalid = 0
    for count, (number, row) in enumerate(_raw_rows(text, format), 1):
        if count > MAX_EXAMPLES:
            raise ImportRejected(f"A dataset can hold at most {MAX_EXAMPLES:,} examples.")
        problems = _problems(number, row)
        if not problems:
            try:
                examples.append(Example.model_validate(row))
                continue
            except ValidationError as exc:
                problems = _validation_errors(number, exc)
        invalid += 1
        errors += problems
    if not examples and not invalid:
        raise ImportRejected("The file contains no examples.")
    return Parsed(examples, errors[:_MAX_REPORTED_ERRORS], invalid)
