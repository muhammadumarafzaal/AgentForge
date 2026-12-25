import { z } from "zod";

import type { AgentConfig, CatalogModel } from "./api";
import { defaultRetrieval, fromRetrieval, retrievalFields, toRetrieval } from "./knowledge";

const integer = (min: number, max: number) =>
  z
    .number(`Enter a number from ${min} to ${max}.`)
    .int("Enter a whole number.")
    .min(min, `Enter at least ${min}.`)
    .max(max, `Enter at most ${max}.`);

/** The server checks the schema itself; this only catches text that is not a JSON object. */
const jsonObjectOrEmpty = z.string().refine((text) => {
  if (!text.trim()) return true;
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value);
  } catch {
    return false;
  }
}, "Enter a JSON object.");

const modelKey = z.string().min(1, "Choose a model.");

/** Mirrors the server's AgentConfig, which validates again before saving. */
export const configSchema = z.object({
  system_prompt: z.string().max(50_000),
  primary: modelKey,
  fallbacks: z.array(modelKey).max(3),
  routing: z.enum(["priority", "lowest_cost"]),
  max_output_tokens: integer(1, 128_000),
  temperature: z.number().min(0, "Enter 0 to 2.").max(2, "Enter 0 to 2.").nullable(),
  effort: z.enum(["default", "low", "medium", "high", "xhigh", "max"]),
  tools: z.array(z.string()),
  output_schema: jsonObjectOrEmpty,
  mcp_tools: z.array(z.string()).max(50, "Attach at most 50 MCP tools."),
  max_iterations: integer(1, 50),
  timeout_seconds: integer(5, 900),
  max_total_tokens: integer(100, 5_000_000),
  max_attempts: integer(1, 5),
  backoff_seconds: z.number("Enter 0 to 30.").min(0, "Enter 0 to 30.").max(30, "Enter 0 to 30."),
  knowledge_base_ids: z.array(z.string()).max(10, "Choose at most 10."),
  ...retrievalFields,
  history_tokens: integer(0, 500_000),
  namespaces: z.array(z.enum(["user", "agent", "project"])),
  recall_limit: integer(0, 50),
  retention_days: integer(1, 3650).nullable(),
});

export type ConfigForm = z.infer<typeof configSchema>;

const SEPARATOR = "::";
type Ref = { provider_id: string; model: string };
export const refKey = (ref: Ref) => `${ref.provider_id}${SEPARATOR}${ref.model}`;
export function parseRef(key: string): Ref {
  // Model names may contain colons (llama3:8b); provider ids are UUIDs and never do.
  const split = key.indexOf(SEPARATOR);
  return { provider_id: key.slice(0, split), model: key.slice(split + SEPARATOR.length) };
}

export const defaultConfig: ConfigForm = {
  system_prompt: "",
  primary: "",
  fallbacks: [],
  routing: "priority",
  max_output_tokens: 4096,
  temperature: null,
  effort: "default",
  tools: [],
  output_schema: "",
  mcp_tools: [],
  max_iterations: 8,
  timeout_seconds: 120,
  max_total_tokens: 100_000,
  max_attempts: 3,
  backoff_seconds: 1,
  knowledge_base_ids: [],
  ...defaultRetrieval,
  history_tokens: 8000,
  namespaces: [],
  recall_limit: 10,
  retention_days: 90,
};

export function toForm(config: AgentConfig): ConfigForm {
  const { model, limits, retry } = config;
  return {
    system_prompt: config.system_prompt,
    primary: refKey(model.primary),
    fallbacks: model.fallbacks.map(refKey),
    routing: model.routing,
    max_output_tokens: model.max_output_tokens,
    temperature: model.temperature ?? null,
    effort: model.effort ?? "default",
    tools: config.tools,
    output_schema: config.output_schema ? JSON.stringify(config.output_schema, null, 2) : "",
    mcp_tools: config.mcp_tools,
    ...limits,
    ...retry,
    knowledge_base_ids: config.knowledge.knowledge_base_ids,
    ...fromRetrieval(config.knowledge.retrieval),
    ...config.memory,
  };
}

export function toConfig(form: ConfigForm, supports: { temperature: boolean; effort: boolean }) {
  return {
    system_prompt: form.system_prompt,
    model: {
      primary: parseRef(form.primary),
      fallbacks: form.fallbacks.map(parseRef),
      routing: form.routing,
      max_output_tokens: form.max_output_tokens,
      temperature: supports.temperature ? form.temperature : null,
      effort: supports.effort && form.effort !== "default" ? form.effort : null,
    },
    tools: form.tools,
    output_schema: form.output_schema.trim() ? JSON.parse(form.output_schema) : null,
    mcp_tools: form.mcp_tools,
    limits: {
      max_iterations: form.max_iterations,
      timeout_seconds: form.timeout_seconds,
      max_total_tokens: form.max_total_tokens,
    },
    retry: { max_attempts: form.max_attempts, backoff_seconds: form.backoff_seconds },
    knowledge: { knowledge_base_ids: form.knowledge_base_ids, retrieval: toRetrieval(form) },
    memory: {
      history_tokens: form.history_tokens,
      namespaces: form.namespaces,
      recall_limit: form.recall_limit,
      retention_days: form.retention_days,
    },
  };
}

export type ConfigChange = { path: string; before: string; after: string };

/** The database may return the keys of an object in another order than they were sent in. */
const stable = (value: unknown) =>
  JSON.stringify(value, (_, item: unknown) =>
    typeof item === "object" && item !== null && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => (a < b ? -1 : 1)))
      : item,
  );

const show = (value: unknown) =>
  value === null || value === undefined
    ? "Not set"
    : typeof value === "string"
      ? value || "Empty"
      : stable(value);

/** List the settings that differ between two configurations. */
export function diffConfigs(before: unknown, after: unknown, path = ""): ConfigChange[] {
  const isObject = (value: unknown): value is Record<string, unknown> =>
    typeof value === "object" && value !== null && !Array.isArray(value);
  if (isObject(before) && isObject(after)) {
    const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
    return [...keys].flatMap((key) =>
      diffConfigs(before[key], after[key], path ? `${path}.${key}` : key),
    );
  }
  return stable(before) === stable(after)
    ? []
    : [{ path, before: show(before), after: show(after) }];
}

export function modelOptions(models: CatalogModel[], providerNames: Map<string, string>) {
  return models.map((model) => ({
    value: refKey({ provider_id: model.provider_id, model: model.model }),
    label: `${model.display_name} · ${providerNames.get(model.provider_id) ?? "Unknown provider"}`,
  }));
}
