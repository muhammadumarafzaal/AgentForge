"use client";

import { Bar, BarChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { metricName, type ComparedMetric } from "@/lib/evaluation";

const SERIES = [
  { key: "improved", name: "Better", color: "var(--chart-succeeded)" },
  { key: "unchanged", name: "Same", color: "var(--chart-grid)" },
  { key: "regressed", name: "Worse", color: "var(--chart-failed)" },
] as const;

function ChangesTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: { payload: ComparedMetric }[];
}) {
  const metric = payload?.[0]?.payload;
  if (!active || !metric) return null;
  return (
    <div className="rounded-md border bg-popover px-3 py-2 text-xs shadow-md">
      <p className="mb-1 font-medium">{metricName(metric)}</p>
      {SERIES.map(({ key, name, color }) => (
        <p key={key} className="flex items-center gap-2">
          <span className="size-2 rounded-xs" style={{ background: color }} aria-hidden />
          {name}
          <span className="ml-auto pl-4 tabular-nums">{metric[key]}</span>
        </p>
      ))}
    </div>
  );
}

/** How many examples got better or worse. The table on the same page holds the same numbers. */
export function ChangesChart({ metrics }: { metrics: ComparedMetric[] }) {
  const shown = metrics.filter((metric) => metric.pairs > 0);
  if (shown.length === 0) return null;
  return (
    <figure className="rounded-lg border bg-card p-4">
      <figcaption className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">Examples that changed</span>
        <span className="flex gap-4 text-xs text-muted-foreground">
          {SERIES.map(({ key, name, color }) => (
            <span key={key} className="flex items-center gap-1.5">
              <span className="size-2 rounded-xs" style={{ background: color }} aria-hidden />
              {name}
            </span>
          ))}
        </span>
      </figcaption>
      <div aria-hidden style={{ height: shown.length * 32 + 28 }}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart
            accessibilityLayer={false}
            data={shown}
            layout="vertical"
            margin={{ top: 0, right: 8, bottom: 0, left: 0 }}
          >
            <XAxis
              type="number"
              domain={[0, "dataMax"]}
              allowDecimals={false}
              tickLine={false}
              axisLine={{ stroke: "var(--chart-grid)" }}
              tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
            />
            <YAxis
              type="category"
              dataKey={metricName}
              width={128}
              tickFormatter={(name: string) => (name.length > 20 ? `${name.slice(0, 19)}…` : name)}
              tickLine={false}
              axisLine={false}
              tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
            />
            <Tooltip
              content={<ChangesTooltip />}
              cursor={{ fill: "var(--muted)", opacity: 0.5 }}
            />
            {SERIES.map(({ key, color }) => (
              <Bar
                key={key}
                dataKey={key}
                stackId="changes"
                fill={color}
                stroke="var(--card)"
                strokeWidth={2}
                maxBarSize={18}
                isAnimationActive={false}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
}
