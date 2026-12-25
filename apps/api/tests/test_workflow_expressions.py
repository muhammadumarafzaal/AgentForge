import pytest

from agentforge.workflows.expressions import (
    ExpressionError,
    Operation,
    RuleSet,
    Scope,
    apply_operation,
    holds,
    render,
    render_value,
    template_references,
)

SCOPE = Scope(
    {"name": "Ada", "count": 3, "ok": True},
    {"search": {"results": [{"title": "First"}], "text": "Hello World"}, "empty": {"text": None}},
)


def test_references_follow_keys_and_positions_only():
    assert render("Hi {{ input.name }}: {{nodes.search.results.0.title}}", SCOPE) == "Hi Ada: First"
    assert render("{{ input.count }} {{ input.ok }} {{ nodes.search.results }}", SCOPE) == (
        '3 true [{"title": "First"}]'
    )
    assert render("[{{ nodes.not_run.text }}]", SCOPE) == "[]"
    assert render_value({"n": "{{ input.count }}", "t": ["{{input.count}}!"]}, SCOPE) == {
        "n": 3,
        "t": ["3!"],
    }


@pytest.mark.parametrize(
    "reference",
    [
        "input.__class__",
        "input.name.__class__",
        "input.name.upper",
        "nodes.search.results.append",
        "nodes.search.results.-1",
        "input.items",
        "input.missing",
    ],
)
def test_attributes_and_methods_cannot_be_reached(reference):
    with pytest.raises(ExpressionError):
        SCOPE.resolve(reference)


@pytest.mark.parametrize(
    "template",
    [
        "{{ input.name.upper() }}",
        "{{ __import__('os').system('x') }}",
        "{{ input.count + 1 }}",
        "{{ input['name'] }}",
        "{{ config.secret }}",
        "{{ nodes }}",
        "{{ }}",
        "{{ input.name",
        "{{ {{ input.name }} }}",
    ],
)
def test_templates_accept_references_and_nothing_else(template):
    with pytest.raises(ExpressionError):
        template_references(template)


def test_substituted_text_is_not_a_template_again():
    scope = Scope({"text": "{{ input.secret }}", "secret": "s3cret"}, {})
    assert render("{{ input.text }}", scope) == "{{ input.secret }}"


@pytest.mark.parametrize(
    ("left", "operator", "right", "expected"),
    [
        ("input.name", "equals", "Ada", True),
        ("input.count", "equals", "3.0", True),
        ("input.ok", "equals", "true", True),
        ("input.name", "not_equals", "Bob", True),
        ("nodes.search.text", "contains", "world", True),
        ("nodes.search.text", "not_contains", "mars", True),
        ("nodes.search.text", "starts_with", "Hello", True),
        ("input.count", "greater_than", "2", True),
        ("input.count", "less_than", "{{ input.count }}", False),
        ("input.count", "at_least", "3", True),
        ("input.count", "at_most", "2", False),
        ("nodes.empty.text", "is_empty", "", True),
        ("nodes.not_run.text", "is_empty", "", True),
        ("nodes.search.results", "is_not_empty", "", True),
        ("input.ok", "is_true", "", True),
        ("input.ok", "is_false", "", False),
    ],
)
def test_operators(left, operator, right, expected):
    rules = {"rules": [{"left": left, "operator": operator, "right": right}]}
    assert holds(RuleSet.model_validate(rules), SCOPE) is expected


def test_rules_combine_with_all_or_any():
    rules = [
        {"left": "input.name", "operator": "equals", "right": "Ada"},
        {"left": "input.count", "operator": "equals", "right": "9"},
    ]
    assert not holds(RuleSet.model_validate({"rules": rules}), SCOPE)
    assert holds(RuleSet.model_validate({"rules": rules, "match": "any"}), SCOPE)


def test_comparing_text_as_a_number_is_an_error():
    rules = {"rules": [{"left": "input.name", "operator": "greater_than", "right": "1"}]}
    with pytest.raises(ExpressionError, match="not both numbers"):
        holds(RuleSet.model_validate(rules), SCOPE)


def test_operations():
    assert apply_operation(Operation.TRIM, " a ") == "a"
    assert apply_operation(Operation.UPPERCASE, "a") == "A"
    assert apply_operation(Operation.LOWERCASE, "A") == "a"
    assert apply_operation(Operation.TO_NUMBER, "4.50") == 4.5
    assert apply_operation(Operation.PARSE_JSON, '{"a": [1]}') == {"a": [1]}
    assert apply_operation(Operation.LENGTH, [1, 2]) == 2
    assert apply_operation(Operation.KEEP, None) is None
    for operation, value in (
        (Operation.TO_NUMBER, "x"),
        (Operation.TO_NUMBER, "1e999999999"),
        (Operation.TO_NUMBER, "NaN"),
        (Operation.PARSE_JSON, "{"),
        (Operation.PARSE_JSON, "NaN"),
    ):
        with pytest.raises(ExpressionError):
            apply_operation(operation, value)
