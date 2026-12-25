"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { Overview } from "@/lib/api";
import { formatNumber } from "@/lib/format";

type Day = Overview["daily"][number];
const shortDay = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  timeZone: "UTC",
});
const label = (day: string) => shortDay.format(new Date(`${day}T00:00:00Z`));

const SERIES = [
  { key: "succeeded", name: "Succeeded", color: "var(--chart-succeeded)" },
  { key: "failed", name: "Failed", color: "var(--chart-failed)" },
] as const;

function DayTooltip({ active, payload }: { active?: boolean; payload?: { payload: Day }[] }) {
  const day = payload?.[0]?.payload;
  if (!active || !day) return null;
  return (
    <div className="rounded-md border bg-popover px-3 py-2 text-xs shadow-md">
      <p className="mb-1 font-medium">{label(day.day)}</p>
      {SERIES.map(({ key, name, color }) => (
        <p key={key} className="flex items-center gap-2">
          <span className="size-2 rounded-xs" style={{ background: color }} aria-hidden />
          {name}
          <span className="ml-auto pl-4 tabular-nums">{day[key]}</span>
        </p>
      ))}
      <p className="mt-1 text-muted-foreground">{formatNumber(day.tokens)} tokens</p>
    </div>
  );
}

export function DailyRunsChart({ daily }: { daily: Day[] }) {
  return (
    <figure className="rounded-lg border bg-card p-4">
      <figcaption className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">Finished runs per day</span>
        <span className="flex gap-4 text-xs text-muted-foreground">
          {SERIES.map(({ key, name, color }) => (
            <span key={key} className="flex items-center gap-1.5">
              <span className="size-2 rounded-xs" style={{ background: color }} aria-hidden />
              {name}
            </span>
          ))}
        </span>
      </figcaption>
      <div aria-hidden className="h-52">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart accessibilityLayer={false} data={daily} margin={{ top: 4, right: 0, bottom: 0, left: -20 }}>
            <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
            <XAxis
              dataKey="day"
              tickFormatter={label}
              tickLine={false}
              axisLine={{ stroke: "var(--chart-grid)" }}
              tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
              minTickGap={16}
            />
            <YAxis
              allowDecimals={false}
              tickLine={false}
              axisLine={false}
              tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
            />
            <Tooltip content={<DayTooltip />} cursor={{ fill: "var(--muted)", opacity: 0.5 }} />
            {SERIES.map(({ key, color }, index) => (
              <Bar
                key={key}
                dataKey={key}
                stackId="runs"
                fill={color}
                stroke="var(--card)"
                strokeWidth={2}
                maxBarSize={28}
                radius={index === SERIES.length - 1 ? [4, 4, 0, 0] : 0}
                isAnimationActive={false}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <table className="sr-only">
        <caption>Finished runs per day</caption>
        <thead>
          <tr>
            <th scope="col">Day</th>
            <th scope="col">Succeeded</th>
            <th scope="col">Failed</th>
          </tr>
        </thead>
        <tbody>
          {daily.map((day) => (
            <tr key={day.day}>
              <th scope="row">{label(day.day)}</th>
              <td>{day.succeeded}</td>
              <td>{day.failed}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
