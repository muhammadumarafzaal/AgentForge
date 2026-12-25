import { useInfiniteQuery, useQuery } from "@tanstack/react-query";

import { api, type Agent, type Page, type Workflow } from "./api";
import type { components } from "./api-types";

type Schemas = components["schemas"];
export type TraceSummary = Schemas["TraceSummaryOut"];
export type TracePage = Schemas["TracePageOut"];
export type Trace = Schemas["TraceOut"];
export type Span = Schemas["SpanOut"];
export type SpanDetail = Schemas["SpanDetailOut"];
export type SpanKind = Schemas["SpanKind"];
export type SpanStatus = Schemas["SpanStatus"];
export type Analytics = Schemas["AnalyticsOut"];
export type AnalyticsDay = Schemas["AnalyticsDayOut"];
export type AnalyticsGroup = Schemas["AnalyticsGroupOut"];
export type ErrorGroup = Schemas["ErrorGroupOut"];
export type Retention = Schemas["RetentionOut"];

const HOUR = 3_600_000;

/** How far back a search goes. The address keeps the name, so a link stays relative to today. */
export const RANGES = [
  { value: "1h", label: "Last hour", ms: HOUR },
  { value: "24h", label: "Last 24 hours", ms: 24 * HOUR },
  { value: "7d", label: "Last 7 days", ms: 7 * 24 * HOUR },
  { value: "30d", label: "Last 30 days", ms: 30 * 24 * HOUR },
  { value: "90d", label: "Last 90 days", ms: 90 * 24 * HOUR },
  { value: "custom", label: "From and to…", ms: 0 },
] as const;
export const DEFAULT_RANGE = "7d";

/** The filters that the address and the API give the same name. */
export const FILTERS = [
  "text",
  "status",
  "project_id",
  "agent_id",
  "agent_version_id",
  "workflow_id",
  "workflow_version_id",
  "model",
  "tool",
  "error_code",
  "min_duration_ms",
  "min_cost_usd",
  "mock",
  "experiment_id",
] as const;
export type FilterName = (typeof FILTERS)[number];

/** Turn the search parameters of the page into those of the API. */
export function traceQuery(params: URLSearchParams, now = Date.now()): URLSearchParams {
  const query = new URLSearchParams();
  for (const name of FILTERS) {
    const value = params.get(name)?.trim();
    // The API searches for at least two characters. One is somebody who is still typing.
    if (value && !(name === "text" && value.length < 2)) query.set(name, value);
  }
  if (params.get("range") === "custom") {
    for (const name of ["since", "until"]) {
      const time = Date.parse(params.get(name) ?? "");
      if (!Number.isNaN(time)) query.set(name, new Date(time).toISOString());
    }
    if (query.has("since") || !query.has("text")) return query;
  }
  const range =
    RANGES.find(({ value, ms }) => value === params.get("range") && ms > 0) ??
    RANGES.find(({ value }) => value === DEFAULT_RANGE)!;
  query.set("since", new Date(now - range.ms).toISOString());
  return query;
}

export function useTraces(params: URLSearchParams) {
  return useInfiniteQuery({
    queryKey: ["traces", "list", params.toString()],
    queryFn: ({ pageParam }) => {
      const query = traceQuery(params);
      if (pageParam) query.set("cursor", pageParam);
      return api.get<TracePage>(`/observability/traces?${query}`);
    },
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    placeholderData: (previous) => previous,
  });
}

export const useTrace = (id: string) =>
  useQuery({
    queryKey: ["traces", id],
    queryFn: () => api.get<Trace>(`/observability/traces/${id}`),
    refetchInterval: ({ state }) => (state.data && !state.data.finished_at ? 2000 : false),
  });

export const useSpan = (traceId: string, span: Span) =>
  useQuery({
    // A span that is still open gets its output later.
    queryKey: ["traces", traceId, "spans", span.id, span.ended_at],
    queryFn: () => api.get<SpanDetail>(`/observability/traces/${traceId}/spans/${span.id}`),
  });

export const useTraceNames = () =>
  useQuery({
    queryKey: ["traces", "names"],
    queryFn: () => api.get<Schemas["TraceNamesOut"]>("/observability/names"),
  });

/** Agents and workflows to filter by. */
export const useTraceOwners = () => ({
  agents: useQuery({
    queryKey: ["agents", "list", "all"],
    queryFn: () => api.get<Page<Agent>>("/agents?limit=100"),
  }),
  workflows: useQuery({
    queryKey: ["workflows", "list", "all"],
    queryFn: () => api.get<Page<Workflow>>("/workflows?limit=100"),
  }),
});

export type Period = { days: string; project_id: string | null; mock: string | null };

/** Days begin and end where the reader is. */
export function periodQuery({ days, project_id, mock }: Period): URLSearchParams {
  const { timeZone: timezone } = Intl.DateTimeFormat().resolvedOptions();
  const query = new URLSearchParams({ days, timezone });
  if (project_id) query.set("project_id", project_id);
  if (mock) query.set("mock", mock);
  return query;
}

export function useAnalytics(period: Period) {
  const query = periodQuery(period).toString();
  return useQuery({
    queryKey: ["analytics", query],
    queryFn: () => api.get<Analytics>(`/observability/analytics?${query}`),
    placeholderData: (previous) => previous,
  });
}

export function useErrorGroups(period: Period) {
  const query = periodQuery(period).toString();
  return useQuery({
    queryKey: ["analytics", "errors", query],
    queryFn: () => api.get<ErrorGroup[]>(`/observability/errors?${query}`),
    placeholderData: (previous) => previous,
  });
}

export const useRetention = () =>
  useQuery({
    queryKey: ["retention"],
    queryFn: () => api.get<Retention>("/observability/retention"),
  });

/** Failed runs among those that ended by themselves. Null when there is none. */
export const errorRate = ({ succeeded, failed }: { succeeded: number; failed: number }) =>
  succeeded + failed === 0 ? null : failed / (succeeded + failed);

export const formatRate = (rate: number | null) =>
  rate === null
    ? "–"
    : `${(rate * 100).toFixed(rate > 0 && rate < 0.1 ? 1 : 0).replace(/\.0$/, "")}%`;

export const spanDuration = (span: Span) =>
  span.ended_at ? Date.parse(span.ended_at) - Date.parse(span.started_at) : null;

export function hasChildren(spans: Span[], index: number): boolean {
  return (spans[index + 1]?.depth ?? 0) > (spans[index]?.depth ?? 0);
}

/** The spans that are not inside a closed one. They arrive depth first. */
export function visibleSpans(spans: Span[], closed: ReadonlySet<string>): Span[] {
  const visible: Span[] = [];
  let hiddenBelow = Infinity;
  for (const span of spans) {
    if (span.depth > hiddenBelow) continue;
    hiddenBelow = closed.has(span.id) ? span.depth : Infinity;
    visible.push(span);
  }
  return visible;
}

export type TimeScale = {
  /** Where a moment is, from 0 to 1. */
  position: (time: number) => number;
  /** True when time spent waiting for people is drawn shorter than it was. */
  shortened: boolean;
};

const LEAVES = new Set<SpanKind>(["model", "tool", "mcp", "retrieval", "embedding", "memory"]);
/** The share of the width that is left for one shortened wait. */
const WAIT_SHARE = 0.06;

/**
 * Maps time to a position in the waterfall. Somebody may take a day to approve what then takes a
 * second, so long waits during which nothing else happened are drawn at a fixed width.
 */
export function timeScale(spans: Span[], now: number): TimeScale {
  const interval = (span: Span): [number, number] => [
    Date.parse(span.started_at),
    span.ended_at ? Date.parse(span.ended_at) : now,
  ];
  const all = spans.map(interval);
  const start = Math.min(...all.map(([from]) => from));
  const end = Math.max(start + 1, ...all.map(([, to]) => to));
  const busy = spans.filter((span) => LEAVES.has(span.kind)).map(interval);
  let waits = spans
    .filter((span) => span.kind === "approval")
    .map(interval)
    .sort(([a], [b]) => a - b);
  // Waits at the same time count once.
  waits = waits.reduce<[number, number][]>((merged, [from, to]) => {
    const last = merged.at(-1);
    if (last && from <= last[1]) last[1] = Math.max(last[1], to);
    else merged.push([from, to]);
    return merged;
  }, []);
  waits = waits.filter(([from, to]) => !busy.some(([a, b]) => a < to && b > from));
  const active = end - start - waits.reduce((sum, [from, to]) => sum + to - from, 0);
  const width = Math.max(1, active) * WAIT_SHARE;
  waits = waits.filter(([from, to]) => to - from > width * 3);
  const saved = (time: number) =>
    waits.reduce((sum, [from, to]) => {
      const inside = Math.min(Math.max(time - from, 0), to - from);
      return sum + inside * (1 - width / (to - from));
    }, 0);
  const total = end - start - saved(end);
  return {
    position: (time) =>
      Math.min(1, Math.max(0, (Math.min(time, end) - start - saved(time)) / total)),
    shortened: waits.length > 0,
  };
}
