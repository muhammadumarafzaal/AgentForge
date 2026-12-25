import { describe, expect, it } from "vitest";

import { configSchema, defaultConfig, diffConfigs, toConfig, toForm } from "@/lib/agent-form";
import type { AgentConfig } from "@/lib/api";
import { deviceName, formatCost, formatDuration } from "@/lib/format";
import { attributesSchema, matchReason, parseAttributes } from "@/lib/knowledge";
import { safeNext } from "@/lib/navigation";

describe("agent form", () => {
  const form = { ...defaultConfig, primary: "abc-123::llama3:8b", temperature: 0.5, filter: "team = a=b" };

  it("round-trips a configuration, including model names with colons", () => {
    const config = toConfig(form, { temperature: true, effort: false });
    expect(config.model.primary).toEqual({ provider_id: "abc-123", model: "llama3:8b" });
    expect(toForm({ schema_version: 1, ...config } as AgentConfig)).toEqual(form);
  });

  it("keeps an output schema as an object and rejects anything else", () => {
    const config = toConfig(
      { ...form, output_schema: '{"type": "object"}' },
      { temperature: true, effort: false },
    );
    expect(config.output_schema).toEqual({ type: "object" });
    expect(toForm(config as AgentConfig).output_schema).toBe('{\n  "type": "object"\n}');
    const { output_schema } = configSchema.shape;
    expect(["", " ", "{}"].every((text) => output_schema.safeParse(text).success)).toBe(true);
    expect(["{", "[]", "null", "5"].some((text) => output_schema.safeParse(text).success)).toBe(false);
  });

  it("drops settings the provider does not accept", () => {
    const { model } = toConfig({ ...form, effort: "high" }, { temperature: false, effort: true });
    expect(model).toMatchObject({ temperature: null, effort: "high" });
  });

  it("lists only the settings that changed", () => {
    const before = { limits: { a: 1, b: 2 }, tools: ["x"], prompt: "" };
    const after = { limits: { a: 1, b: 3 }, tools: ["x"], prompt: "Hi" };
    expect(diffConfigs(before, after)).toEqual([
      { path: "limits.b", before: "2", after: "3" },
      { path: "prompt", before: "Empty", after: "Hi" },
    ]);
  });

  it("does not take another order of keys for a change", () => {
    const before = { rules: [{ left: "a", right: "1" }] };
    expect(diffConfigs(before, { rules: [{ right: "1", left: "a" }] })).toEqual([]);
    expect(diffConfigs(before, { rules: [{ right: "2", left: "a" }] })).toEqual([
      {
        path: "rules",
        before: '[{"left":"a","right":"1"}]',
        after: '[{"left":"a","right":"2"}]',
      },
    ]);
  });
});

describe("knowledge", () => {
  it("reads attributes from lines, keeping an equals sign in the value", () => {
    expect(parseAttributes(" team = finance \n\nformula=a=b")).toEqual({
      team: "finance",
      formula: "a=b",
    });
    expect(attributesSchema.safeParse("team finance").success).toBe(false);
    expect(attributesSchema.safeParse("= finance").success).toBe(false);
  });
  it("explains a match from the rankings that found it", () => {
    const none = { similarity: null, vector_rank: null, keyword_rank: null, matched_terms: [] };
    expect(matchReason({ ...none, vector_rank: 2, similarity: 0.714 })).toBe(
      "Ranked number 2 by meaning (similarity 0.71)",
    );
    expect(
      matchReason({
        vector_rank: 1,
        similarity: 0.5,
        keyword_rank: 3,
        matched_terms: ["refund", "policy"],
      }),
    ).toBe("Ranked number 1 by meaning (similarity 0.50) and number 3 by words (refund, policy)");
  });
});

describe("formatting", () => {
  it("never shows an unknown cost as zero", () => {
    expect(formatCost(null)).toBe("Unknown");
    expect(formatCost("0.00000000")).toBe("$0.00");
    expect(formatCost("0.00000100")).toBe("<$0.0001");
    expect(formatCost("1.5")).toBe("$1.50");
  });
  it("names a browser that also claims to be others", () => {
    const edge = "Mozilla/5.0 (Windows NT 10.0) Chrome/140.0 Safari/537.36 Edg/140.0";
    expect(deviceName(edge)).toBe("Edge on Windows");
    expect(deviceName("curl/8.0")).toBe("Unknown device");
  });
  it("formats durations", () => {
    expect([null, 12, 1500, 61_000].map(formatDuration)).toEqual(["–", "12 ms", "1.5 s", "1 min 1 s"]);
  });
});

describe("safeNext", () => {
  it.each([
    ["/agents?tab=test", "/agents?tab=test"],
    ["https://evil.example", "/"],
    ["//evil.example", "/"],
    ["/\\evil.example", "/"],
    ["/\t/evil.example", "/"],
    ["javascript:alert(1)", "/"],
    [null, "/"],
  ])("%s", (input, expected) => expect(safeNext(input)).toBe(expected));
});
