import { z } from "zod";

import { parseRef, refKey } from "./agent-form";
import type { Evaluator } from "./evaluation";

export type EvaluatorConfig = Evaluator["latest_version"]["config"];
export type EvaluatorType = NonNullable<EvaluatorConfig["type"]>;

export const EVALUATOR_TYPES: { value: EvaluatorType; label: string; description: string }[] = [
  {
    value: "exact_match",
    label: "Exact match",
    description: "The answer is the expected answer.",
  },
  {
    value: "contains",
    label: "Contains",
    description: "The answer contains certain text.",
  },
  {
    value: "json_schema",
    label: "Valid JSON",
    description: "The answer is JSON that matches a schema.",
  },
  {
    value: "tool_selection",
    label: "Tool selection",
    description: "Precision: how many of the tools used were expected. Recall: how many of the expected tools were used.",
  },
  {
    value: "tool_arguments",
    label: "Tool arguments",
    description: "The share of expected calls that were made with the expected arguments.",
  },
  {
    value: "trajectory",
    label: "Trajectory",
    description: "The agent used the expected tools, call by call.",
  },
  {
    value: "retrieval",
    label: "Retrieval",
    description: "How well the documents that the agent found match the expected sources.",
  },
  {
    value: "semantic_similarity",
    label: "Semantic similarity",
    description: "How close the answer is in meaning to the expected answer, according to an embedding model.",
  },
  {
    value: "judge",
    label: "Model as judge",
    description: "A model rates each answer from 1 to 5 and explains why. This costs money and can be wrong, so compare it with ratings by people.",
  },
];

export const typeLabel = (type: string | undefined) =>
  EVALUATOR_TYPES.find(({ value }) => value === type)?.label ?? "Evaluator";

const isJsonObject = (text: string) => {
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value);
  } catch {
    return false;
  }
};

/** One flat form for all types. Only the fields of the chosen type are checked. */
export const evaluatorSchema = z
  .object({
    project_id: z.string().min(1, "Choose a project."),
    name: z.string().trim().min(1, "Enter a name.").max(120),
    description: z.string().max(2000),
    type: z.enum(EVALUATOR_TYPES.map(({ value }) => value) as [EvaluatorType, ...EvaluatorType[]]),
    ignore_case: z.boolean(),
    ignore_whitespace: z.boolean(),
    ignore_punctuation: z.boolean(),
    values: z.string(),
    match: z.enum(["all", "any"]),
    output_schema: z.string(),
    allow_extra: z.boolean(),
    mode: z.enum(["strict", "unordered", "subset"]),
    k: z.number().nullable(),
    provider_id: z.string(),
    model: z.string().trim(),
    dimensions: z.number().nullable(),
    criterion: z.enum(["answer_relevance", "faithfulness", "custom"]),
    rubric: z.string().max(10_000),
    judge: z.string(),
  })
  .superRefine((form, context) => {
    const require = (path: keyof typeof form, valid: boolean, message: string) => {
      if (!valid) context.addIssue({ code: "custom", path: [path], message });
    };
    const between = (value: number | null, min: number, max: number) =>
      value !== null && Number.isInteger(value) && value >= min && value <= max;
    if (form.type === "json_schema")
      require("output_schema", isJsonObject(form.output_schema), "Enter a JSON object.");
    if (form.type === "retrieval")
      require("k", between(form.k, 1, 50), "Enter a whole number from 1 to 50.");
    if (form.type === "semantic_similarity") {
      require("provider_id", form.provider_id !== "", "Choose a provider.");
      require("model", form.model !== "", "Enter a model.");
      require("dimensions", between(form.dimensions, 8, 4096), "Enter a whole number from 8 to 4096.");
    }
    if (form.type === "judge") {
      require("judge", form.judge !== "", "Choose a model.");
      if (form.criterion === "custom")
        require("rubric", form.rubric.trim() !== "", "Describe what the judge should look for.");
    }
  });
export type EvaluatorForm = z.infer<typeof evaluatorSchema>;

export const emptyEvaluator: EvaluatorForm = {
  project_id: "",
  name: "",
  description: "",
  type: "exact_match",
  ignore_case: true,
  ignore_whitespace: true,
  ignore_punctuation: false,
  values: "",
  match: "all",
  output_schema: "",
  allow_extra: false,
  mode: "strict",
  k: 5,
  provider_id: "",
  model: "",
  dimensions: null,
  criterion: "answer_relevance",
  rubric: "",
  judge: "",
};

export function toEvaluatorForm(evaluator: Evaluator): EvaluatorForm {
  const { config } = evaluator.latest_version;
  const form: EvaluatorForm = {
    ...emptyEvaluator,
    project_id: evaluator.project_id,
    name: evaluator.name,
    description: evaluator.description,
  };
  switch (config.type) {
    case "contains":
      return { ...form, ...config, values: (config.values ?? []).join("\n") };
    case "json_schema":
      return {
        ...form,
        type: "json_schema",
        output_schema: JSON.stringify(config.output_schema, null, 2),
      };
    case "semantic_similarity":
      return {
        ...form,
        type: "semantic_similarity",
        ...config.model,
        dimensions: config.dimensions,
      };
    case "judge":
      return {
        ...form,
        type: "judge",
        criterion: config.criterion,
        rubric: config.rubric ?? "",
        judge: refKey(config.model),
      };
    default:
      return { ...form, ...config } as EvaluatorForm;
  }
}

export function toEvaluatorConfig(form: EvaluatorForm) {
  const { type } = form;
  switch (type) {
    case "exact_match":
      return {
        type,
        ignore_case: form.ignore_case,
        ignore_whitespace: form.ignore_whitespace,
        ignore_punctuation: form.ignore_punctuation,
      };
    case "contains":
      return {
        type,
        values: form.values
          .split("\n")
          .map((value) => value.trim())
          .filter(Boolean),
        match: form.match,
        ignore_case: form.ignore_case,
      };
    case "json_schema":
      return { type, output_schema: JSON.parse(form.output_schema) };
    case "tool_selection":
      return { type };
    case "tool_arguments":
      return { type, allow_extra: form.allow_extra };
    case "trajectory":
      return { type, mode: form.mode };
    case "retrieval":
      return { type, k: form.k };
    case "semantic_similarity":
      return {
        type,
        model: { provider_id: form.provider_id, model: form.model },
        dimensions: form.dimensions,
      };
    case "judge":
      return {
        type,
        criterion: form.criterion,
        rubric: form.criterion === "custom" ? form.rubric : "",
        model: parseRef(form.judge),
      };
  }
}
