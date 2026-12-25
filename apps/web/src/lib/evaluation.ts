import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { z } from "zod";

import { api, request, type Page } from "./api";
import type { components } from "./api-types";
import { formatCost, formatDuration, formatNumber } from "./format";
import { followEvents } from "./run-events";
import { coalesce } from "./workflow-queries";

type Schemas = components["schemas"];
export type Dataset = Schemas["DatasetOut"];
export type DatasetVersion = Schemas["DatasetVersionOut"];
export type DatasetVersionDetail = Schemas["DatasetVersionDetailOut"];
export type Example = Schemas["Example"];
export type ImportPreview = Schemas["ImportPreviewOut"];
export type FileFormat = Schemas["FileFormat"];
export type Evaluator = Schemas["EvaluatorOut"];
export type Metric = Schemas["MetricOut"];
export type Unit = Schemas["Unit"];
export type ExperimentSummary = Schemas["ExperimentSummaryOut"];
export type Experiment = Schemas["ExperimentOut"];
export type ExperimentStatus = Schemas["ExperimentStatus"];
export type Variant = Schemas["VariantOut"];
export type Average = Schemas["AverageOut"];
export type Threshold = Schemas["Threshold"];
export type Result = Schemas["ResultOut"];
export type ResultStatus = Schemas["ResultStatus"];
export type ResultFilter = Schemas["ResultFilter"];
export type ResultDetail = Schemas["ResultDetailOut"];
export type ResultRow = Schemas["ExampleResultsOut"];
export type Score = Schemas["ScoreOut"];
export type ReviewItem = Schemas["ReviewItemOut"];
export type Comparison = Schemas["ComparisonOut"];
export type ComparedMetric = Schemas["ComparedMetricOut"];
export type Verdict = Schemas["Verdict"];

export const LIST_LIMIT = 100;

export const useDatasets = (params: string) =>
  useQuery({
    queryKey: ["datasets", "list", params],
    queryFn: () => api.get<Page<Dataset>>(`/datasets?${params}`),
    placeholderData: keepPreviousData,
  });

export const useDataset = (id: string) =>
  useQuery({ queryKey: ["datasets", id], queryFn: () => api.get<Dataset>(`/datasets/${id}`) });

export const useDatasetVersions = (id: string) =>
  useQuery({
    queryKey: ["datasets", id, "versions"],
    queryFn: () =>
      api.get<Page<DatasetVersion>>(`/datasets/${id}/versions?limit=${LIST_LIMIT}`),
  });

export const useDatasetVersion = (id: string, number: number | undefined) =>
  useQuery({
    queryKey: ["dataset-version", id, number],
    queryFn: () => api.get<DatasetVersionDetail>(`/datasets/${id}/versions/${number}`),
    enabled: number !== undefined,
    staleTime: Infinity, // Versions never change.
  });

export const useEvaluators = (params: string, enabled = true) =>
  useQuery({
    queryKey: ["evaluators", params],
    queryFn: () => api.get<Page<Evaluator>>(`/evaluators?${params}`),
    placeholderData: keepPreviousData,
    enabled,
  });

export const useExperiments = (params: string) =>
  useQuery({
    queryKey: ["experiments", "list", params],
    queryFn: () => api.get<Page<ExperimentSummary>>(`/experiments?${params}`),
    placeholderData: keepPreviousData,
    refetchInterval: ({ state }) =>
      state.data?.items.some((experiment) => isActive(experiment.status)) ? 3000 : false,
  });

export const isActive = (status: ExperimentStatus) => status === "queued" || status === "running";

/** An experiment, reloaded whenever its event stream reports something. */
export function useExperiment(id: string) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["experiments", id],
    queryFn: () => api.get<Experiment>(`/experiments/${id}`),
    // The stream is what keeps this current. This covers a lost connection.
    refetchInterval: ({ state }) =>
      state.data && isActive(state.data.status) ? 5000 : false,
  });
  const active = query.data !== undefined && isActive(query.data.status);
  useEffect(() => {
    if (!active) return;
    const abort = new AbortController();
    const reload = coalesce(async () => {
      if (abort.signal.aborted) return;
      await queryClient.invalidateQueries({ queryKey: ["experiments", id] });
      // Examples can finish many times a second.
      await new Promise((resolve) => setTimeout(resolve, 500));
    });
    void followEvents(`/experiments/${id}/events`, abort.signal, () => void reload());
    return () => abort.abort();
  }, [id, active, queryClient]);
  return query;
}

export const useResults = (id: string, params: string) =>
  useQuery({
    // Below the experiment, so that its events reload the results as well.
    queryKey: ["experiments", id, "results", params],
    queryFn: () => api.get<Page<ResultRow>>(`/experiments/${id}/results?${params}`),
    placeholderData: keepPreviousData,
  });

export const useResult = (id: string) =>
  useQuery({
    queryKey: ["experiment-results", id],
    queryFn: () => api.get<ResultDetail>(`/experiment-results/${id}`),
  });

export const useReviews = (params: string) =>
  useQuery({
    queryKey: ["reviews", params],
    queryFn: () => api.get<Page<ReviewItem>>(`/reviews?${params}`),
  });

export const useComparison = (baseline: string, candidate: string) =>
  useQuery({
    queryKey: ["comparison", baseline, candidate],
    queryFn: () =>
      api.get<Comparison>(`/experiments/compare?baseline=${baseline}&candidate=${candidate}`),
  });

/** What every run reports, without an evaluator. Mirrors RUN_METRICS on the server. */
export const RUN_METRICS: Metric[] = [
  { metric: "completed", label: "Completed", unit: "score", higher_is_better: true },
  { metric: "latency", label: "Latency", unit: "ms", higher_is_better: false },
  { metric: "tokens", label: "Tokens", unit: "tokens", higher_is_better: false },
  { metric: "cost", label: "Cost", unit: "usd", higher_is_better: false },
].map((metric) => ({ ...metric, key: `run:${metric.metric}` }) as Metric);

export const metricName = (metric: Metric) =>
  metric.evaluator_name ? `${metric.evaluator_name}: ${metric.label}` : metric.label;

const decimal = (value: number, digits: number) =>
  value.toFixed(digits).replace(/^-(0(\.0*)?)$/, "$1");

/** Shares are shown in percent, and the other values in their own unit. */
export function formatValue(unit: Unit, value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  switch (unit) {
    case "score":
      return `${decimal(value * 100, Number.isInteger(value * 100) ? 0 : 1)}%`;
    case "rating":
      return `${decimal(value, Number.isInteger(value) ? 0 : 1)} of 5`;
    case "similarity":
      return decimal(value, 2);
    case "ms":
      return value < 0 ? `-${formatDuration(-value)}` : formatDuration(value);
    case "tokens":
      return formatNumber(Math.round(value));
    case "usd":
      return value < 0 ? `-${formatCost(String(-value))}` : formatCost(String(value));
  }
}

/** A difference, always with its sign. A share changes by percentage points. */
export function formatDifference(unit: Unit, value: number | null): string {
  if (value === null) return "–";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  const size = Math.abs(value);
  if (unit === "score") return `${sign}${decimal(size * 100, 1)} points`;
  if (unit === "rating") return `${sign}${decimal(size, 2)}`;
  return `${sign}${formatValue(unit, size)}`;
}

/** Thresholds are entered in the unit that is shown, so 80 means 80 percent. */
export const UNIT_LABEL: Record<Unit, string> = {
  score: "%",
  rating: "of 5",
  similarity: "",
  ms: "ms",
  tokens: "tokens",
  usd: "$",
};
export const toThresholdValue = (unit: Unit, entered: number) =>
  unit === "score" ? entered / 100 : entered;

export const variantName = (variant: Pick<Variant, "agent_name" | "version">) =>
  `${variant.agent_name} v${variant.version}`;

/** What changed for each example, the worst first. Examples without a value on one side are last. */
export function exampleChanges(
  examples: Comparison["examples"],
  metric: Pick<Metric, "key" | "higher_is_better">,
) {
  return examples
    .map((example) => {
      const baseline = example.baseline[metric.key] ?? null;
      const candidate = example.candidate[metric.key] ?? null;
      const difference = baseline === null || candidate === null ? null : candidate - baseline;
      return {
        id: example.example_id,
        position: example.position,
        input: example.input_preview,
        baseline,
        candidate,
        difference,
        /** Positive when the candidate is better. */
        gain: difference === null ? null : metric.higher_is_better ? difference : -difference,
      };
    })
    .sort(
      (a, b) => (a.gain ?? Infinity) - (b.gain ?? Infinity) || a.position - b.position,
    );
}

export const countResults = (experiment: Pick<ExperimentSummary, "results">) => {
  const count = (status: ResultStatus) => experiment.results[status] ?? 0;
  return {
    finished: count("succeeded") + count("failed") + count("needs_approval"),
    failed: count("failed"),
    needsApproval: count("needs_approval"),
    left: count("pending") + count("running") + count("cancelled"),
  };
};

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** Text that is empty or JSON of the wanted kind. */
const jsonText = (check: (value: unknown) => boolean, message: string) =>
  z.string().refine((text) => {
    if (!text.trim()) return true;
    try {
      return check(JSON.parse(text));
    } catch {
      return false;
    }
  }, message);

const isTool = (value: unknown) =>
  isObject(value) &&
  typeof value.name === "string" &&
  value.name !== "" &&
  Object.keys(value).every((key) => key === "name" || key === "arguments") &&
  (value.arguments === undefined || value.arguments === null || isObject(value.arguments));

export const exampleSchema = z.object({
  input: z.string().max(100_000).refine((text) => text.trim() !== "", "Enter the input."),
  expected_output: z.string().max(100_000),
  /** Empty when nothing is expected in particular. An empty list expects that no tool is used. */
  expected_tools: jsonText(
    (value) => Array.isArray(value) && value.length <= 50 && value.every(isTool),
    'Enter a JSON list such as [{"name": "search", "arguments": {}}].',
  ),
  expected_sources: z.string(),
  tags: z.string(),
  metadata: jsonText(isObject, "Enter a JSON object."),
});
export type ExampleForm = z.infer<typeof exampleSchema>;

const lines = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

export const toExampleForm = (example?: Example): ExampleForm => ({
  input: example?.input ?? "",
  expected_output: example?.expected_output ?? "",
  expected_tools: example?.expected_tools ? JSON.stringify(example.expected_tools, null, 2) : "",
  expected_sources: example?.expected_sources?.join("\n") ?? "",
  tags: example?.tags.join(", ") ?? "",
  metadata:
    example && Object.keys(example.metadata).length > 0
      ? JSON.stringify(example.metadata, null, 2)
      : "",
});

export const fromExampleForm = (form: ExampleForm): Example => ({
  input: form.input,
  expected_output: form.expected_output || null,
  expected_tools: form.expected_tools.trim() ? JSON.parse(form.expected_tools) : null,
  expected_sources: lines(form.expected_sources).length > 0 ? lines(form.expected_sources) : null,
  tags: form.tags
    .split(",")
    .map((tag) => tag.trim())
    .filter(Boolean),
  metadata: form.metadata.trim() ? JSON.parse(form.metadata) : {},
});

/** Only what an example consists of, without its id and position. */
export const toExample = (example: Example): Example => ({
  input: example.input,
  expected_output: example.expected_output,
  expected_tools: example.expected_tools,
  expected_sources: example.expected_sources,
  tags: example.tags,
  metadata: example.metadata,
});

/** The format of a file, judged by its name. */
export function fileFormat(name: string): FileFormat | null {
  const extension = name.toLowerCase().split(".").pop();
  if (extension === "csv" || extension === "json") return extension;
  return extension === "jsonl" || extension === "ndjson" ? "jsonl" : null;
}

export async function previewImport(file: File): Promise<ImportPreview> {
  const format = fileFormat(file.name);
  if (!format) throw new Error("Choose a CSV, JSON or JSONL file.");
  const response = await request(`/datasets/import-preview?format=${format}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  return response.json();
}
