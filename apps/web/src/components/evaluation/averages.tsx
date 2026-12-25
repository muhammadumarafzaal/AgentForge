"use client";

import { useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { Picker } from "@/components/picker";
import { MockBadge } from "@/components/run-status";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  formatValue,
  metricName,
  variantName,
  type Average,
  type Experiment,
  type Metric,
} from "@/lib/evaluation";

/** How many examples an average covers. An average without this would hide the failures. */
function Coverage({ average }: { average: Average }) {
  const applicable = average.total - average.not_applicable;
  const skipped = average.not_applicable > 0 && `, ${average.not_applicable} not applicable`;
  if (applicable === 0) return "not applicable";
  return (
    <span className={average.missing > 0 ? "text-warning" : undefined}>
      {average.scored} of {applicable} scored{skipped}
    </span>
  );
}

export function AverageTable({ experiment }: { experiment: Experiment }) {
  const found = new Map(experiment.averages.map((a) => [`${a.metric} ${a.variant_id}`, a]));
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Average</TableHead>
            {experiment.variants.map((variant) => (
              <TableHead key={variant.id} className="text-right">
                {variantName(variant)}
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {experiment.metrics.map((metric) => (
            <TableRow key={metric.key}>
              <TableHead scope="row" className="max-w-56 truncate font-normal">
                {metricName(metric)}
              </TableHead>
              {experiment.variants.map((variant) => {
                const average = found.get(`${metric.key} ${variant.id}`);
                return (
                  <TableCell key={variant.id} className="text-right tabular-nums">
                    <span className="flex items-center justify-end gap-2">
                      {average?.is_mock && metric.evaluator_version_id && <MockBadge />}
                      <span className="font-medium">
                        {formatValue(metric.unit, average?.mean)}
                      </span>
                    </span>
                    <span className="block text-xs text-muted-foreground">
                      {average && <Coverage average={average} />}
                    </span>
                  </TableCell>
                );
              })}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

type Point = { name: string; value: number | null; average: Average };

function PointTooltip({
  active,
  payload,
  metric,
}: {
  active?: boolean;
  payload?: { payload: Point }[];
  metric: Metric;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point) return null;
  return (
    <div className="rounded-md border bg-popover px-3 py-2 text-xs shadow-md">
      <p className="font-medium">{point.name}</p>
      <p className="mt-1 tabular-nums">
        {metricName(metric)}: {formatValue(metric.unit, point.value)}
      </p>
      <p className="text-muted-foreground">
        <Coverage average={point.average} />
      </p>
    </div>
  );
}

const DOMAIN: Partial<Record<Metric["unit"], [number, number]>> = { score: [0, 1], rating: [0, 5] };

/** One metric for each agent version. The table above holds the same numbers for everyone. */
export function AverageChart({ experiment }: { experiment: Experiment }) {
  const first = experiment.metrics.find((m) => m.evaluator_version_id) ?? experiment.metrics[0];
  const [key, setKey] = useState(first.key);
  const metric = experiment.metrics.find((m) => m.key === key) ?? first;
  const data: Point[] = experiment.variants.flatMap((variant) => {
    const average = experiment.averages.find(
      (a) => a.metric === metric.key && a.variant_id === variant.id,
    );
    return average ? [{ name: variantName(variant), value: average.mean, average }] : [];
  });
  return (
    <figure className="rounded-lg border bg-card p-4">
      <figcaption className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">Average per agent version</span>
        <Picker
          aria-label="Metric of the chart"
          className="w-56"
          value={metric.key}
          onChange={setKey}
          options={experiment.metrics.map((m) => ({ value: m.key, label: metricName(m) }))}
        />
      </figcaption>
      {data.every((point) => point.value === null) ? (
        <p className="grid h-52 place-items-center text-sm text-muted-foreground">
          No example has a value for this metric.
        </p>
      ) : (
        <div aria-hidden className="h-52">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart accessibilityLayer={false} data={data} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
              <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
              <XAxis
                dataKey="name"
                tickLine={false}
                axisLine={{ stroke: "var(--chart-grid)" }}
                tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
              />
              <YAxis
                width={64}
                domain={DOMAIN[metric.unit]}
                tickCount={metric.unit === "rating" ? 6 : 5}
                tickFormatter={(value: number) => formatValue(metric.unit, value)}
                tickLine={false}
                axisLine={false}
                tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
              />
              <Tooltip
                content={<PointTooltip metric={metric} />}
                cursor={{ fill: "var(--muted)", opacity: 0.5 }}
              />
              <Bar
                dataKey="value"
                fill="var(--chart-succeeded)"
                maxBarSize={48}
                radius={[4, 4, 0, 0]}
                isAnimationActive={false}
              />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </figure>
  );
}
