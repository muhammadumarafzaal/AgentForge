"use client";

import { useState } from "react";
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatCompact, formatCost, formatDuration, formatNumber } from "@/lib/format";
import { errorRate, formatRate, type AnalyticsDay } from "@/lib/observability";

type Series = {
  name: string;
  color: string;
  value: (day: AnalyticsDay) => number | null;
  /** Lines are told apart by their strokes, not by colour alone. */
  dash?: string;
};
type Measure = {
  key: string;
  label: string;
  shape: "bar" | "line";
  series: Series[];
  format: (value: number) => string;
  axis?: (value: number) => string;
};

const BLUE = "var(--chart-succeeded)";
const RED = "var(--chart-failed)";
const spent = (day: AnalyticsDay) => day.spend.input_tokens + day.spend.output_tokens;

const MEASURES: Measure[] = [
  {
    key: "runs",
    label: "Runs",
    shape: "bar",
    format: formatNumber,
    axis: formatCompact,
    series: [
      { name: "Succeeded", color: BLUE, value: (day) => day.succeeded },
      { name: "Failed", color: RED, value: (day) => day.failed },
    ],
  },
  {
    key: "errors",
    label: "Error rate",
    shape: "bar",
    format: formatRate,
    series: [{ name: "Error rate", color: RED, value: errorRate }],
  },
  {
    key: "latency",
    label: "Latency",
    shape: "line",
    format: formatDuration,
    series: [
      { name: "p50", color: BLUE, value: (day) => day.latency.p50_ms },
      { name: "p95", color: BLUE, value: (day) => day.latency.p95_ms, dash: "6 4" },
      { name: "p99", color: BLUE, value: (day) => day.latency.p99_ms, dash: "1 5" },
    ],
  },
  {
    key: "tokens",
    label: "Tokens",
    shape: "bar",
    format: formatNumber,
    axis: formatCompact,
    series: [{ name: "Tokens", color: BLUE, value: spent }],
  },
  {
    key: "cost",
    label: "Cost",
    shape: "bar",
    format: (value) => formatCost(String(value)),
    series: [{ name: "Known cost", color: BLUE, value: (day) => Number(day.spend.cost_usd) }],
  },
];

const shortDay = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  timeZone: "UTC",
});
const dayLabel = (day: string) => shortDay.format(new Date(`${day}T00:00:00Z`));
const show = (measure: Measure, value: number | null) =>
  value === null ? "–" : measure.format(value);

function Key({ series, shape }: { series: Series; shape: Measure["shape"] }) {
  if (shape === "bar")
    return <span className="size-2 rounded-xs" style={{ background: series.color }} aria-hidden />;
  return (
    <svg width="20" height="8" aria-hidden>
      <line
        x1="1"
        x2="19"
        y1="4"
        y2="4"
        stroke={series.color}
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={series.dash}
      />
    </svg>
  );
}

function DayTooltip({
  active,
  payload,
  measure,
}: {
  active?: boolean;
  payload?: { payload: AnalyticsDay }[];
  measure: Measure;
}) {
  const day = payload?.[0]?.payload;
  if (!active || !day) return null;
  return (
    <div className="rounded-md border bg-popover px-3 py-2 text-xs shadow-md">
      <p className="mb-1 font-medium">{dayLabel(day.day)}</p>
      {measure.series.map((series) => (
        <p key={series.name} className="flex items-center gap-2">
          <Key series={series} shape={measure.shape} />
          {series.name}
          <span className="ml-auto pl-4 tabular-nums">{show(measure, series.value(day))}</span>
        </p>
      ))}
      {measure.key === "cost" && day.spend.unpriced > 0 && (
        <p className="mt-1 text-warning">{formatNumber(day.spend.unpriced)} calls without a price</p>
      )}
    </div>
  );
}

export function TrendChart({ daily }: { daily: AnalyticsDay[] }) {
  const [selected, setSelected] = useState("runs");
  const measure = MEASURES.find(({ key }) => key === selected) ?? MEASURES[0];
  const empty = daily.every((day) => measure.series.every((series) => !series.value(day)));
  return (
    <figure className="rounded-lg border bg-card p-4">
      <figcaption className="mb-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <Tabs
          value={selected}
          onValueChange={(value: string) => setSelected(value)}
          className="max-w-full overflow-x-auto"
        >
          <TabsList aria-label="Measure">
            {MEASURES.map(({ key, label }) => (
              <TabsTrigger key={key} value={key}>
                {label}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        {measure.series.length > 1 && (
          <span className="flex gap-4 text-xs text-muted-foreground">
            {measure.series.map((series) => (
              <span key={series.name} className="flex items-center gap-1.5">
                <Key series={series} shape={measure.shape} />
                {series.name}
              </span>
            ))}
          </span>
        )}
      </figcaption>
      {empty ? (
        <p className="grid h-52 place-items-center text-sm text-muted-foreground">
          Nothing to show for this period.
        </p>
      ) : (
        <div aria-hidden className="h-52">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart
              accessibilityLayer={false}
              data={daily}
              margin={{ top: 4, right: 0, bottom: 0, left: 0 }}
            >
              <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
              <XAxis
                dataKey="day"
                tickFormatter={dayLabel}
                tickLine={false}
                axisLine={{ stroke: "var(--chart-grid)" }}
                tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
                minTickGap={16}
              />
              <YAxis
                width={56}
                allowDecimals={!["runs", "tokens"].includes(measure.key)}
                tickFormatter={measure.axis ?? measure.format}
                tickLine={false}
                axisLine={false}
                tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
              />
              <Tooltip
                content={<DayTooltip measure={measure} />}
                cursor={
                  measure.shape === "bar"
                    ? { fill: "var(--muted)", opacity: 0.5 }
                    : { stroke: "var(--muted-foreground)" }
                }
              />
              {measure.series.map((series, index) =>
                measure.shape === "bar" ? (
                  <Bar
                    key={`${measure.key}-${series.name}`}
                    dataKey={series.value}
                    stackId="all"
                    fill={series.color}
                    stroke="var(--card)"
                    strokeWidth={measure.series.length > 1 ? 2 : 0}
                    maxBarSize={28}
                    radius={index === measure.series.length - 1 ? [4, 4, 0, 0] : 0}
                    isAnimationActive={false}
                  />
                ) : (
                  <Line
                    key={`${measure.key}-${series.name}`}
                    dataKey={series.value}
                    stroke={series.color}
                    strokeWidth={2}
                    strokeLinecap="round"
                    strokeDasharray={series.dash}
                    // Days without a run leave a gap. A dot shows a day that stands alone.
                    dot={{ r: 2.5, fill: series.color, strokeDasharray: "none" }}
                    isAnimationActive={false}
                  />
                ),
              )}
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      )}
      {/* A table ignores the height of sr-only and would make the page longer. */}
      <div className="sr-only">
        <table>
          <caption>Runs, latency, tokens and cost per day</caption>
          <thead>
            <tr>
              <th scope="col">Day</th>
              {MEASURES.flatMap(({ key, series }) =>
                series.map(({ name }) => (
                  <th key={key + name} scope="col">
                    {name}
                  </th>
                )),
              )}
            </tr>
          </thead>
          <tbody>
            {daily.map((day) => (
              <tr key={day.day}>
                <th scope="row">{dayLabel(day.day)}</th>
                {MEASURES.flatMap((each) =>
                  each.series.map((series) => (
                    <td key={each.key + series.name}>{show(each, series.value(day))}</td>
                  )),
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
