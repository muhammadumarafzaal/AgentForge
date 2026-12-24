/** Turns the JSON Schema of a tool into a readable list and a simple form. */

type Json = Record<string, unknown>;

export type SchemaField = {
  name: string;
  kind: "text" | "number" | "boolean" | "choice" | "json";
  type: string;
  required: boolean;
  description: string;
  rules: string[];
  choices: unknown[];
};

const isObject = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const RULES: [string, string][] = [
  ["minimum", "at least"],
  ["maximum", "at most"],
  ["exclusiveMinimum", "more than"],
  ["exclusiveMaximum", "less than"],
  ["minLength", "min length"],
  ["maxLength", "max length"],
  ["minItems", "min items"],
  ["maxItems", "max items"],
  ["pattern", "pattern"],
  ["format", "format"],
  ["default", "default"],
];

function typeName(schema: Json): string {
  const { type, items } = schema;
  if (Array.isArray(type)) return type.join(" or ");
  if (type === "array") {
    const inner = isObject(items) ? typeName(items) : "any";
    return `list of ${inner}`;
  }
  return typeof type === "string" ? type : "any";
}

function kindOf(schema: Json): SchemaField["kind"] {
  if (Array.isArray(schema.enum) && schema.enum.length > 0) return "choice";
  if (schema.type === "string") return "text";
  if (schema.type === "number" || schema.type === "integer") return "number";
  if (schema.type === "boolean") return "boolean";
  return "json";
}

export function schemaFields(schema: unknown): SchemaField[] {
  if (!isObject(schema) || !isObject(schema.properties)) return [];
  const required = Array.isArray(schema.required) ? schema.required : [];
  return Object.entries(schema.properties).map(([name, value]) => {
    const property = isObject(value) ? value : {};
    return {
      name,
      kind: kindOf(property),
      type: typeName(property),
      required: required.includes(name),
      description: typeof property.description === "string" ? property.description : "",
      rules: RULES.filter(([key]) => property[key] !== undefined).map(([key, label]) => {
        const rule = property[key];
        return `${label} ${typeof rule === "string" ? rule : JSON.stringify(rule)}`;
      }),
      choices: Array.isArray(property.enum) ? property.enum : [],
    };
  });
}

/** Text of a form control. For choices it is the index, because a choice may be any JSON value. */
export type FormValues = Record<string, string>;

export function buildArguments(
  fields: SchemaField[],
  values: FormValues,
): { arguments: Json; errors: Record<string, string> } {
  const result: [string, unknown][] = [];
  const errors: Record<string, string> = {};
  for (const field of fields) {
    const value = values[field.name] ?? "";
    if (value === "") {
      if (!field.required) continue;
      if (field.kind === "text") result.push([field.name, ""]);
      else errors[field.name] = "Enter a value.";
      continue;
    }
    if (field.kind === "text") result.push([field.name, value]);
    else if (field.kind === "boolean") result.push([field.name, value === "true"]);
    else if (field.kind === "choice") result.push([field.name, field.choices[Number(value)]]);
    else if (field.kind === "number") {
      if (Number.isFinite(Number(value))) result.push([field.name, Number(value)]);
      else errors[field.name] = "Enter a number.";
    } else {
      try {
        result.push([field.name, JSON.parse(value)]);
      } catch {
        errors[field.name] = "Enter valid JSON.";
      }
    }
  }
  // fromEntries defines own properties, so a parameter named __proto__ is only data.
  return { arguments: Object.fromEntries(result), errors };
}
