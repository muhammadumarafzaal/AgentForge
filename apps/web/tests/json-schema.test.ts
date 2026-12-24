import { describe, expect, it } from "vitest";

import { buildArguments, schemaFields } from "@/lib/json-schema";

const schema = {
  type: "object",
  properties: {
    order_id: { type: "string", maxLength: 10, description: "Order number" },
    limit: { type: "integer", minimum: 1, default: 5 },
    urgent: { type: "boolean" },
    status: { enum: ["open", 2, null] },
    tags: { type: "array", items: { type: "string" } },
  },
  required: ["order_id", "tags"],
};

describe("schemaFields", () => {
  it("describes each parameter", () => {
    const fields = schemaFields(schema);
    expect(fields.map((f) => [f.name, f.kind, f.type, f.required])).toEqual([
      ["order_id", "text", "string", true],
      ["limit", "number", "integer", false],
      ["urgent", "boolean", "boolean", false],
      ["status", "choice", "any", false],
      ["tags", "json", "list of string", true],
    ]);
    expect(fields[0]).toMatchObject({ description: "Order number", rules: ["max length 10"] });
    expect(fields[1].rules).toEqual(["at least 1", "default 5"]);
  });

  it.each([null, [], "x", {}, { properties: [] }, { properties: { a: true } }])(
    "survives an unusual schema: %j",
    (value) => expect(() => schemaFields(value)).not.toThrow(),
  );
});

describe("buildArguments", () => {
  const fields = schemaFields(schema);

  it("converts each value and leaves out empty optional ones", () => {
    const values = { order_id: "A-1", limit: "3", urgent: "false", status: "1", tags: '["x"]' };
    expect(buildArguments(fields, values)).toEqual({
      arguments: { order_id: "A-1", limit: 3, urgent: false, status: 2, tags: ["x"] },
      errors: {},
    });
    expect(buildArguments(fields, { tags: "[]" }).arguments).toEqual({ order_id: "", tags: [] });
  });

  it("reports values that cannot be sent", () => {
    expect(buildArguments(fields, { limit: "many", tags: "[" }).errors).toEqual({
      limit: "Enter a number.",
      tags: "Enter valid JSON.",
    });
    expect(buildArguments(fields, {}).errors).toEqual({ tags: "Enter a value." });
  });

  it("treats a hostile parameter name as data", () => {
    const hostile = schemaFields(JSON.parse('{"properties": {"__proto__": {"type": "object"}}}'));
    const built = buildArguments(hostile, { ["__proto__"]: '{"admin": true}' });
    expect((built.arguments as { admin?: boolean }).admin).toBeUndefined();
  });
});
