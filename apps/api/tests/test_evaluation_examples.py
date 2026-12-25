import csv
import io
import json

import pytest

from agentforge.evaluation.examples import (
    COLUMNS,
    MAX_EXAMPLES,
    Example,
    FileFormat,
    ImportRejected,
    parse_file,
    write_csv,
    write_file,
)

CSV, JSON, JSONL = FileFormat.CSV, FileFormat.JSON, FileFormat.JSONL


def errors(data: str | bytes, format: FileFormat) -> list[tuple]:
    parsed = parse_file(data if isinstance(data, bytes) else data.encode(), format)
    return [(error.row, error.field, error.message) for error in parsed.errors]


def test_csv_of_a_spreadsheet():
    data = (
        "\ufeffinput,expected_output,tags,expected_sources,expected_tools,metadata\r\n"
        '"How long, exactly?",30 days, refunds ; billing,refunds.md,'
        '"[{""name"": ""search"", ""arguments"": {""q"": 1}}]","{""id"": 7}"\r\n'
        ",,,,,\r\n"
        "Hello,,,,[],\r\n"
    ).encode()
    first, second = parse_file(data, CSV).examples
    assert first.input == "How long, exactly?"
    assert (first.tags, first.expected_sources) == (["refunds", "billing"], ["refunds.md"])
    assert first.expected_tools[0].arguments == {"q": 1}
    assert first.metadata == {"id": 7}
    # Expecting no tool is something else than expecting nothing in particular.
    assert (second.expected_tools, second.expected_output, second.expected_sources) == (
        [],
        None,
        None,
    )


def test_every_bad_row_is_reported_and_the_others_stay_usable():
    data = 'input,expected_tools,tags\nfine,,\n,,a\nbroken,{oops,\nwrong,"[{""tool"": 1}]",\n'
    parsed = parse_file(data.encode(), CSV)
    assert [example.input for example in parsed.examples] == ["fine"]
    assert parsed.invalid_rows == 3
    found = [(error.row, error.field) for error in parsed.errors]
    assert found == [
        (3, "input"),
        (4, "expected_tools"),
        (5, "expected_tools.0.name"),
        (5, "expected_tools.0.tool"),
    ]
    assert parsed.errors[1].message == "This is not valid JSON"


def test_json_lines_name_the_line():
    data = '{"input": "a"}\n\n{"input": \n[1]\n{"input": "b", "answer": "c"}\n{"input": NaN}\n'
    assert errors(data, JSONL) == [
        (3, None, "This line is not valid JSON"),
        (4, None, "An example has to be a JSON object"),
        (5, "answer", "Extra inputs are not permitted"),
        (6, None, "This line is not valid JSON"),
    ]


@pytest.mark.parametrize(
    ("example", "field"),
    [
        ({"input": "   "}, None),
        ({"input": "null \0 character"}, None),
        ({"input": "half a pair \ud800"}, "input"),
        ({"input": "x", "metadata": {"half": "\ud800"}}, None),
        ({"input": "x", "metadata": {"deep": ["\0"]}}, None),
        ({"input": "x", "metadata": {"\0": 1}}, None),
        ({"input": "x", "metadata": {"long": "y" * 50_001}}, None),
        ({"input": "x" * 100_001}, "input"),
        ({"input": "x", "tags": [""]}, "tags.0"),
        ({"input": 5}, "input"),
    ],
)
def test_values_that_cannot_be_stored(example, field):
    [(row, name, _)] = errors(json.dumps([example]), JSON)
    assert (row, name) == (1, field)


@pytest.mark.parametrize(
    ("data", "format", "message"),
    [
        (b"\xff\xfe\x00", CSV, "UTF-8"),
        (b"question,answer\na,b", CSV, "Unknown column 'answer'"),
        (b"tags\na", CSV, "one 'input'"),
        (b"input,input\na,b", CSV, "each column once"),
        (b'input\n"never closed', CSV, "cannot be read"),
        (b"input\n", CSV, "no examples"),
        (b"", CSV, "one 'input'"),
        (b"{", JSON, "not valid JSON"),
        (b'{"input": "a"}', JSON, "a list"),
        (b"[" * 100_000, JSON, "nested too deeply"),
        (b"\n\n", JSONL, "no examples"),
        (b'{"input": "a"}\n' * (MAX_EXAMPLES + 1), JSONL, "at most 1,000"),
    ],
)
def test_files_that_are_refused_as_a_whole(data, format, message):
    with pytest.raises(ImportRejected, match=message):
        parse_file(data, format)


def test_the_list_of_errors_is_limited_but_not_the_count():
    parsed = parse_file(b"[" + b",".join([b"1"] * 500) + b"]", JSON)
    assert (len(parsed.errors), parsed.invalid_rows) == (100, 500)


FORMULAS = ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1", "\uff1d1", "'=1", "''=1", "'quoted'"]


def test_a_spreadsheet_never_sees_a_formula():
    cells = list(csv.reader(io.StringIO(write_csv(["=x"], [{"=x": f} for f in FORMULAS]))))
    assert all(cell[0][0] == "'" for cell in cells)
    # Only text that a spreadsheet would run is changed, and numbers stay numbers.
    assert write_csv(["a", "b"], [{"a": "it's = fine", "b": -1.5}]) == "a,b\r\nit's = fine,-1.5\r\n"


@pytest.mark.parametrize("format", list(FileFormat))
def test_an_export_can_be_imported_again_without_a_difference(format):
    examples = [
        Example(input=text, expected_output=text, tags=["=a", "b;c"], expected_sources=["- x.md"])
        for text in FORMULAS
    ] + [
        Example(input='Line one\nline two, with "quotes"', expected_tools=[], metadata={"a": [1]}),
        Example(input="a", expected_tools=[{"name": "t"}, {"name": "t", "arguments": {"x": "=1"}}]),
        Example(input="No tags"),
    ]
    text = write_file(format, list(COLUMNS), [e.model_dump(mode="json") for e in examples])
    parsed = parse_file(text.encode(), format)
    assert parsed.errors == []
    assert parsed.examples == examples
