from uuid import uuid4

import pytest

from agentforge.workflows.nodes import HANDLERS
from agentforge.workflows.validation import validate
from tests.workflow_support import (
    approval,
    chain,
    edge,
    graph,
    node,
    rule,
    start,
    tool,
    transform,
)


def problems(definition: object) -> set[tuple[str, str | None]]:
    """The problems as (code, node or edge id)."""
    _, found = validate(definition, HANDLERS.keys())
    return {(p.code, p.edge_id or p.node_id) for p in found}


END = node("end")


def condition(node_id: str = "check", left: str = "input.q") -> dict:
    return node("condition", node_id, rules=[rule(left, "is_empty")])


def loop(**back) -> dict:
    """start -> work -> check, and back to work while the check fails."""
    return graph(
        [start("q"), transform("work", text="{{ nodes.work.text }}x"), condition(), END],
        [
            edge("start", "work"),
            edge("work", "check"),
            edge("check", "end", "true"),
            edge("check", "work", "false", **back),
        ],
    )


def fork(*extra_nodes: dict, edges: list[dict]) -> dict:
    nodes = [start("q"), node("parallel"), transform("a", x="1"), transform("b", x="2")]
    base = [edge("start", "parallel"), edge("parallel", "a"), edge("parallel", "b")]
    return graph([*nodes, *extra_nodes, END], [*base, *edges])


JOINED = [edge("a", "join"), edge("b", "join"), edge("join", "end")]


def test_valid_graphs_have_no_problems():
    route = {"key": "short", "when": {"rules": [rule("input.q", "is_empty")]}}
    routed = graph(
        [start("q"), node("router", routes=[route]), END],
        [edge("start", "router"), edge("router", "end", "short"), edge("router", "end", "default")],
    )
    for definition in (
        chain(start("q"), tool(), approval(), output="{{ nodes.tool.text }}"),
        loop(max_iterations=3),
        fork(node("join"), edges=JOINED),
        routed,
    ):
        assert validate(definition, HANDLERS.keys())[1] == []


def test_nested_parallels_join_level_by_level():
    definition = graph(
        [
            start(),
            *(node("parallel", p) for p in ("outer", "inner")),
            *(transform(t, x="1") for t in ("a", "b", "c", "d")),
            *(node("join", j) for j in ("inner_join", "outer_join")),
            END,
        ],
        [
            edge("start", "outer"),
            edge("outer", "a"),
            edge("outer", "inner"),
            edge("inner", "b"),
            edge("inner", "c"),
            edge("b", "inner_join"),
            edge("c", "inner_join"),
            edge("inner_join", "d"),
            edge("d", "outer_join"),
            edge("a", "outer_join"),
            edge("outer_join", "end"),
        ],
    )
    assert problems(definition) == set()


@pytest.mark.parametrize(
    ("definition", "expected"),
    [
        (graph([END], []), {("missing_start", None)}),
        (graph([start()], []), {("missing_end", None)}),
        (
            graph([start(), node("start", "again"), END], [edge("start", "end")]),
            {("multiple_starts", "again"), ("no_path_to_end", "again")},
        ),
        (
            graph([start(), transform("lost", x="1"), END], [edge("start", "end")]),
            {("unreachable", "lost"), ("no_path_to_end", "lost")},
        ),
        (
            graph([start(), END], [edge("start", "end"), edge("start", "ghost")]),
            {("dangling_edge", "start--ghost")},
        ),
        (
            graph([start(), END, END], [edge("start", "end")]),
            {("duplicate_id", None)},
        ),
        (
            graph([start(), END], [edge("start", "end"), edge("end", "start")]),
            {
                ("edge_into_start", "end--start"),
                ("edge_out_of_end", "end--start"),
                ("unbounded_loop", "end--start"),
            },
        ),
        (
            chain(start(), tool(expression="1") | {"config": {"tool": "calculator"}}),
            {("invalid_config", "tool")},
        ),
        (chain(start(), node("tool", tool="rm", arguments={})), {("unknown_tool", "tool")}),
        (chain(start(), transform("t", x="1") | {"timeout_seconds": 0}), {("invalid_config", "t")}),
        (chain(start("q", "q")), {("duplicate_name", "start")}),
        (
            graph(
                [start("q"), condition(), END],
                [edge("start", "check"), edge("check", "end", "true")],
            ),
            {("missing_branch", "check")},
        ),
        (
            graph(
                [start("q"), condition(), END],
                [
                    edge("start", "check"),
                    edge("check", "end", "true"),
                    edge("check", "end", "false"),
                    edge("check", "end", "maybe"),
                ],
            ),
            {("unknown_branch", "check-maybe-end")},
        ),
        (
            graph(
                [start(), transform("a", x="1"), END],
                [edge("start", "a"), edge("start", "end"), edge("a", "end")],
            ),
            {("ambiguous_edge", "start--end")},
        ),
        (loop(), {("unbounded_loop", "check-false-work")}),
        (
            loop(max_iterations=0),
            {
                ("invalid_edge", "check-false-work"),
                ("missing_branch", "check"),
                ("reference_too_early", "work"),
            },
        ),
        (
            graph(
                [start(), transform("a", x="1"), END],
                [edge("start", "a", max_iterations=2), edge("a", "end")],
            ),
            {("invalid_loop", "start--a")},
        ),
    ],
)
def test_structure(definition, expected):
    found = problems(definition)
    assert expected <= found
    assert {code for code, _ in found} == {code for code, _ in expected}


@pytest.mark.parametrize(
    ("definition", "expected"),
    [
        (fork(edges=[edge("a", "end"), edge("b", "end")]), "branch_never_joins"),
        (fork(node("join"), edges=[*JOINED[1:], edge("a", "end")]), "branch_never_joins"),
        (fork(node("join"), edges=[edge("a", "b"), *JOINED[1:]]), "branches_overlap"),
        (
            fork(
                node("join"),
                node("join", "other"),
                edges=[
                    edge("a", "join"),
                    edge("b", "other"),
                    edge("join", "end"),
                    edge("other", "end"),
                ],
            ),
            "several_joins",
        ),
        (
            graph(
                [start(), node("parallel"), transform("a", x="1"), node("join"), END],
                [
                    edge("start", "parallel"),
                    edge("parallel", "a"),
                    edge("a", "join"),
                    edge("join", "end"),
                ],
            ),
            "too_few_branches",
        ),
        (chain(start(), node("join")), "join_without_parallel"),
    ],
)
def test_parallel_branches_have_to_join(definition, expected):
    assert expected in {code for code, _ in problems(definition)}


@pytest.mark.parametrize(
    ("definition", "code"),
    [
        (chain(start(), transform("a", x="{{ input.q }}")), "unknown_reference"),
        (chain(start(), transform("a", x="{{ nodes.ghost.x }}")), "unknown_reference"),
        (chain(start(), tool(expression="{{ nodes.start.nope }}")), "unknown_reference"),
        (
            chain(start(), transform("a", x="{{ nodes.b.x }}"), transform("b", x="1")),
            "reference_too_early",
        ),
        (chain(start(), transform("a", x="{{ nodes.a.x }}")), "reference_too_early"),
        (
            fork(
                node("join"),
                transform("c", x="1"),
                edges=[*JOINED[:1], edge("b", "c"), edge("c", "join"), JOINED[2]],
            )
            | {},
            None,
        ),
        (chain(start(), transform("a", x="{{ open")), "invalid_reference"),
        (
            chain(start(), approval(), tool(expression="{{ nodes.approve.comment }}")),
            "reference_to_approval",
        ),
    ],
)
def test_references(definition, code):
    assert {found for found, _ in problems(definition)} == ({code} if code else set())


def test_parallel_branches_cannot_read_each_other():
    definition = fork(node("join"), edges=JOINED)
    definition["nodes"][2] = transform("a", x="{{ nodes.b.x }}")
    assert problems(definition) == {("reference_too_early", "a")}


def test_planned_node_types_are_reported_as_not_available():
    definition = chain(
        start("q"),
        node("mcp_tool", server_id=str(uuid4()), tool="search", arguments={"q": "{{ input.q }}"}),
        node("retriever", knowledge_base_id=str(uuid4()), query="{{ input.q }}"),
    )
    _, found = validate(definition, HANDLERS.keys())
    assert {(p.code, p.node_id) for p in found} == {
        ("not_available", "mcp_tool"),
        ("not_available", "retriever"),
    }
    assert "not available yet" in found[0].message


def test_all_problems_are_reported_together_with_their_field():
    definition = graph(
        [
            start(),
            transform("a", x="{{ bad", y="{{ input.q }}"),
            node("tool", tool="calculator", arguments={"expression": "1", "extra": 1}),
            node("teleport"),
            END,
        ],
        [edge("start", "a"), edge("a", "tool"), edge("tool", "end")],
    )
    _, found = validate(definition, HANDLERS.keys())
    assert {(p.node_id, p.field) for p in found} == {
        ("a", "config.fields.0.value"),
        ("a", "config.fields.1.value"),
        ("tool", "config.arguments.extra"),
        ("teleport", ""),
    }


@pytest.mark.parametrize("raw", [None, [], {"nodes": 1, "edges": []}, {"nodes": [1], "edges": [1]}])
def test_malformed_definitions_are_reported_not_raised(raw):
    assert problems(raw)
