import { describe, expect, it } from "vitest";

import {
  countResults,
  exampleChanges,
  exampleSchema,
  fileFormat,
  formatDifference,
  formatValue,
  fromExampleForm,
  toExampleForm,
  toThresholdValue,
  type Evaluator,
} from "@/lib/evaluation";
import {
  emptyEvaluator,
  evaluatorSchema,
  toEvaluatorConfig,
  toEvaluatorForm,
  type EvaluatorForm,
} from "@/lib/evaluator-form";

describe("formatValue", () => {
  it.each([
    ["score", 0.5, "50%"],
    ["score", 2 / 3, "66.7%"],
    ["score", 1, "100%"],
    ["rating", 4, "4 of 5"],
    ["rating", 3.25, "3.3 of 5"],
    ["similarity", 0.912, "0.91"],
    ["similarity", -0.001, "0.00"],
    ["ms", 1500, "1.5 s"],
    ["tokens", 1234.4, "1,234"],
    ["usd", 0, "$0.00"],
  ] as const)("shows a %s of %s as %s", (unit, value, text) =>
    expect(formatValue(unit, value)).toBe(text),
  );

  it("never turns a missing value into zero", () => {
    for (const unit of ["score", "usd", "rating"] as const)
      expect(formatValue(unit, null)).toBe("–");
  });
});

it("shows differences with their sign, and shares in points", () => {
  expect(formatDifference("score", 0.125)).toBe("+12.5 points");
  expect(formatDifference("ms", -250)).toBe("−250 ms");
  expect(formatDifference("rating", 0)).toBe("0.00");
  expect(formatDifference("usd", null)).toBe("–");
});

it("enters shares in percent", () => {
  expect(toThresholdValue("score", 80)).toBe(0.8);
  expect(toThresholdValue("rating", 4)).toBe(4);
});

it("counts what is left after a cancelled experiment", () => {
  const found = countResults({ results: { succeeded: 3, failed: 1, needs_approval: 1, cancelled: 2 } });
  expect(found).toEqual({ finished: 5, failed: 1, needsApproval: 1, left: 2 });
});

it("lists the examples that got worse first, and those without a value last", () => {
  const values = (value?: number): Record<string, number> =>
    value === undefined ? {} : { "run:latency": value };
  const example = (position: number, baseline?: number, candidate?: number) => ({
    example_id: String(position),
    position,
    input_preview: "",
    baseline: values(baseline),
    candidate: values(candidate),
  });
  const rows = exampleChanges(
    [example(1, 100, 50), example(2, 100), example(3, 100, 300), example(4, 9, 10)],
    { key: "run:latency", higher_is_better: false },
  );
  expect(rows.map((row) => [row.position, row.gain])).toEqual([
    [3, -200],
    [4, -1],
    [1, 50],
    [2, null],
  ]);
});

it("recognizes files by their name", () => {
  expect(["a.CSV", "b.json", "c.jsonl", "d.ndjson", "e.xlsx", "f"].map(fileFormat)).toEqual([
    "csv",
    "json",
    "jsonl",
    "jsonl",
    null,
    null,
  ]);
});

describe("examples", () => {
  it("survive a round trip through the form", () => {
    const example = {
      input: " keep  spaces ",
      expected_output: "Yes",
      expected_tools: [{ name: "search", arguments: { q: "x" } }],
      expected_sources: ["a.md", "b.md"],
      tags: ["one", "two"],
      metadata: { level: 1 },
    };
    expect(fromExampleForm(toExampleForm(example))).toEqual(example);
  });

  it("keep the difference between no tool and no expectation", () => {
    const form = { ...toExampleForm(), input: "x" };
    expect(fromExampleForm(form).expected_tools).toBeNull();
    expect(fromExampleForm({ ...form, expected_tools: "[]" }).expected_tools).toEqual([]);
    expect(toExampleForm({ ...fromExampleForm(form), expected_tools: [] }).expected_tools).toBe("[]");
  });

  it.each([
    ["input", "  "],
    ["expected_tools", "search"],
    ["expected_tools", '[{"tool": "search"}]'],
    ["expected_tools", '[{"name": "search", "arguments": 1}]'],
    ["metadata", "[1]"],
  ])("refuse %s with %j", (field, value) => {
    const result = exampleSchema.safeParse({ ...toExampleForm(), input: "x", [field]: value });
    expect(result.error?.issues.map((issue) => issue.path[0])).toEqual([field]);
  });
});

describe("evaluators", () => {
  const evaluator = (config: object) =>
    ({
      project_id: "p",
      name: "E",
      description: "",
      latest_version: { config },
    }) as unknown as Evaluator;

  it.each([
    { type: "exact_match", ignore_case: false, ignore_whitespace: false, ignore_punctuation: true },
    { type: "contains", values: ["a b", "c"], match: "any", ignore_case: false },
    { type: "json_schema", output_schema: { type: "object" } },
    { type: "tool_selection" },
    { type: "tool_arguments", allow_extra: true },
    { type: "trajectory", mode: "subset" },
    { type: "retrieval", k: 3 },
    { type: "semantic_similarity", model: { provider_id: "p1", model: "e" }, dimensions: 256 },
    { type: "judge", criterion: "custom", rubric: "Polite?", model: { provider_id: "p1", model: "m" } },
  ])("keep the settings of $type", (config) => {
    const form = toEvaluatorForm(evaluator(config));
    expect(evaluatorSchema.safeParse(form).success).toBe(true);
    expect(toEvaluatorConfig(form)).toEqual(config);
  });

  it("check only the fields of their own type", () => {
    const problems = (changes: Partial<EvaluatorForm>) =>
      evaluatorSchema
        .safeParse({ ...emptyEvaluator, project_id: "p", name: "E", ...changes })
        .error?.issues.map((issue) => issue.path[0]) ?? [];
    expect(problems({})).toEqual([]);
    expect(problems({ type: "json_schema", output_schema: "{" })).toEqual(["output_schema"]);
    expect(problems({ type: "retrieval", k: null })).toEqual(["k"]);
    expect(problems({ type: "judge", criterion: "custom" })).toEqual(["judge", "rubric"]);
    expect(problems({ type: "semantic_similarity" })).toEqual(["provider_id", "model", "dimensions"]);
  });
});
