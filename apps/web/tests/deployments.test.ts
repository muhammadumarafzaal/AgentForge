import { describe, expect, it } from "vitest";

import { keyState, slugify } from "@/lib/deployments";
import { AGENT_INPUT, exampleInput, snippets } from "@/lib/snippets";
import { formatAmount, level } from "@/lib/usage";

describe("slugify", () => {
  it.each([
    ["Support Agent", "support-agent"],
    ["  Ärger & Zölle! ", "arger-zolle"],
    ["a--b__c", "a-b-c"],
    ["日本", ""],
  ])("turns %j into %j", (name, slug) => expect(slugify(name)).toBe(slug));

  it("never ends in a hyphen after it is shortened", () => {
    expect(slugify(`${"a".repeat(62)} tail`)).toBe("a".repeat(62));
  });
});

describe("keyState", () => {
  const now = Date.parse("2026-01-01T00:00:00Z");
  const key = { expires_at: null, revoked_at: null };

  it("knows active, expired and revoked keys", () => {
    expect(keyState(key, now)).toBe("active");
    expect(keyState({ ...key, expires_at: "2026-01-02T00:00:00Z" }, now)).toBe("active");
    expect(keyState({ ...key, expires_at: "2026-01-01T00:00:00Z" }, now)).toBe("expired");
    expect(
      keyState({ expires_at: "2025-01-01T00:00:00Z", revoked_at: "2024-01-01T00:00:00Z" }, now),
    ).toBe("revoked");
  });
});

describe("usage", () => {
  it.each([
    [null, "ok"],
    [79, "ok"],
    [80, "warning"],
    [99, "warning"],
    [100, "reached"],
    [130, "reached"],
  ] as const)("calls %s percent %s", (percent, expected) => expect(level(percent)).toBe(expected));

  it("never shows a small cost as zero", () => {
    expect(formatAmount("max_monthly_cost_usd", "0.000100")).toBe("<$0.01");
    expect(formatAmount("max_monthly_cost_usd", "1234.5")).toBe("$1,234.50");
    expect(formatAmount("max_monthly_tokens", "1234567")).toBe("1,234,567");
  });
});

describe("snippets", () => {
  it("contain the address and read the key from the environment", () => {
    const all = snippets("https://forge.example", "support", AGENT_INPUT);
    expect(all.map(({ value }) => value)).toEqual(["curl", "python", "typescript"]);
    for (const { code } of all) {
      expect(code).toContain("https://forge.example/api/v1/deployments/support");
      expect(code).toContain("AGENTFORGE_API_KEY");
      expect(code).not.toContain("af_live_");
      expect(code).toContain(AGENT_INPUT);
    }
  });

  it("send every field of a workflow, written in the language of the example", () => {
    const input = exampleInput([
      { name: "topic", type: "text", required: true },
      { name: "count", type: "number", required: true },
      { name: "short", type: "boolean", required: false },
    ]);
    const [curl, python, typescript] = snippets("", "flow", input);
    expect(curl.code).toContain(`'{"input": {"topic": "Hello", "count": 1, "short": true}}'`);
    expect(python.code).toContain('json={"input": {"topic": "Hello", "count": 1, "short": True}}');
    expect(typescript.code).toContain(
      '{ input: {"topic": "Hello", "count": 1, "short": true} }',
    );
    expect(typescript.code).toContain("output: unknown;");
    expect(snippets("", "flow", exampleInput([]))[0].code).toContain(`'{"input": {}}'`);
  });
});
