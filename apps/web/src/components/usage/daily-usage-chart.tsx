"use client";

import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatCompact, formatCost, formatNumber } from "@/lib/format";
import type { Usage } from "@/lib/usage";

type Day = Usage["daily"][number];
type Measure = "runs" | "tokens" | "cost_usd";

const MEASURES: { value: Measure; label: string }[] = [
  { value: "runs", label: "Runs" },
  { value: "tokens", label: "Tokens" },
  { value: "cost_usd", label: "Cost" },
];

const shortDay = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  timeZone: "UTC",
});
const dayLabel = (day: string) => shortDay.format(new Date(`${day}T00:00:00Z`));

const format = (measure: Measure, day: Day) =>
  measure === "cost_usd" ? formatCost(day.cost_usd) : formatNumber(day[measure]);

function DayTooltip({
  active,
  payload,
  measure,
}: {
  active?: boolean;
  payload?: { payload: Day }[];
  measure: Measure;
}) {
  const day = payload?.[0]?.payload;
  if (!active || !day) return null;
  return (
    <div className="rounded-md border bg-popover px-3 py-2 text-xs shadow-md">
      <p className="font-medium">{dayLabel(day.day)}</p>
      <p className="mt-1 tabular-nums">
        {MEASURES.find(({ value }) => value === measure)?.label}: {format(measure, day)}
      </p>
    </div>
  );
}

export function DailyUsageChart({ daily }: { daily: Day[] }) {
  const [measure, setMeasure] = useState<Measure>("runs");
  const empty = daily.every((day) => Number(day[measure]) === 0);
  return (
    <figure className="rounded-lg border bg-card p-4">
      <figcaption className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">Per day this month (UTC)</span>
        <Tabs value={measure} onValueChange={(value: Measure) => setMeasure(value)}>
          <TabsList aria-label="Measure">
            {MEASURES.map(({ value, label }) => (
              <TabsTrigger key={value} value={value}>
                {label}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      </figcaption>
      {empty ? (
        <p className="grid h-52 place-items-center text-sm text-muted-foreground">
          Nothing to show for this month yet.
        </p>
      ) : (
        <div aria-hidden className="h-52">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart accessibilityLayer={false} data={daily} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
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
                allowDecimals={measure === "cost_usd"}
                tickFormatter={(value: number) =>
                  measure === "cost_usd" ? formatCost(String(value)) : formatCompact(value)
                }
                tickLine={false}
                axisLine={false}
                tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
              />
              <Tooltip
                content={<DayTooltip measure={measure} />}
                cursor={{ fill: "var(--muted)", opacity: 0.5 }}
              />
              <Bar
                dataKey={(day: Day) => Number(day[measure])}
                fill="var(--chart-succeeded)"
                maxBarSize={28}
                radius={[4, 4, 0, 0]}
                isAnimationActive={false}
              />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
      {/* A table ignores the height of sr-only and would make the page longer. */}
      <div className="sr-only">
        <table>
          <caption>Usage per day this month</caption>
          <thead>
            <tr>
              <th scope="col">Day</th>
              {MEASURES.map(({ value, label }) => (
                <th key={value} scope="col">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {daily.map((day) => (
              <tr key={day.day}>
                <th scope="row">{dayLabel(day.day)}</th>
                {MEASURES.map(({ value }) => (
                  <td key={value}>{format(value, day)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
