"use client";

import { ChartNoAxesColumn } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { tracesHref, usePeriod } from "@/components/observability/period";
import { TrendChart } from "@/components/observability/trend-chart";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatCompact, formatCost, formatDuration, formatNumber } from "@/lib/format";
import {
  errorRate,
  formatRate,
  useAnalytics,
  type Analytics as Statistics,
  type AnalyticsGroup,
} from "@/lib/observability";

function Stat({ label, value, note }: { label: string; value: string; note: ReactNode }) {
  return (
    <div className="bg-card px-4 py-3 last:col-span-2 lg:last:col-span-1">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-lg font-semibold tabular-nums">{value}</dd>
      <dd className="text-xs text-muted-foreground">{note}</dd>
    </div>
  );
}

function Totals({ totals }: { totals: Statistics["totals"] }) {
  const { succeeded, failed, other, latency, spend } = totals;
  return (
    <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border lg:grid-cols-5">
      <Stat
        label="Runs"
        value={formatNumber(succeeded + failed + other)}
        note={other ? `${formatNumber(other)} cancelled or not finished` : "All finished"}
      />
      <Stat
        label="Error rate"
        value={formatRate(errorRate(totals))}
        note={`${formatNumber(failed)} failed`}
      />
      <Stat
        label="Median duration"
        value={formatDuration(latency.p50_ms)}
        note={`p95 ${formatDuration(latency.p95_ms)}, p99 ${formatDuration(latency.p99_ms)}`}
      />
      <Stat
        label="Tokens"
        value={formatCompact(spend.input_tokens + spend.output_tokens)}
        note={`${formatCompact(spend.input_tokens)} in, ${formatCompact(spend.output_tokens)} out`}
      />
      <Stat
        label="Known cost"
        value={formatCost(spend.cost_usd)}
        note={
          spend.unpriced ? (
            <span className="text-warning">
              {formatNumber(spend.unpriced)} {spend.unpriced === 1 ? "call" : "calls"} with unknown
              cost
            </span>
          ) : (
            "Every call has a price"
          )
        }
      />
    </dl>
  );
}

function Breakdown({
  title,
  counted,
  groups,
  href,
}: {
  title: string;
  counted: "Runs" | "Calls";
  groups: AnalyticsGroup[];
  href: (group: AnalyticsGroup) => string;
}) {
  const id = `by-${title.toLowerCase()}`;
  const spent = groups.some((group) => group.spend);
  return (
    <section aria-labelledby={id}>
      <h2 id={id} className="mb-2 font-medium">
        {title}
      </h2>
      {groups.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing in this period.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                {[
                  counted,
                  "Error rate",
                  "p50",
                  "p95",
                  "p99",
                  ...(spent ? ["Tokens", "Known cost", "Unknown cost"] : []),
                ].map((label) => (
                  <TableHead key={label} className="text-right">
                    {label}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {groups.map((group) => (
                <TableRow key={`${group.id}${group.name}${group.provider}`}>
                  <TableCell className="max-w-64">
                    <Link href={href(group)} className="block truncate font-medium hover:underline">
                      {group.name}
                    </Link>
                    {group.provider && (
                      <span className="text-xs text-muted-foreground">{group.provider}</span>
                    )}
                  </TableCell>
                  {[
                    formatNumber(group.count),
                    formatRate(errorRate(group)),
                    formatDuration(group.latency.p50_ms),
                    formatDuration(group.latency.p95_ms),
                    formatDuration(group.latency.p99_ms),
                    ...(group.spend
                      ? [
                          formatNumber(group.spend.input_tokens + group.spend.output_tokens),
                          formatCost(group.spend.cost_usd),
                          group.spend.unpriced
                            ? `${formatNumber(group.spend.unpriced)} ${counted.toLowerCase()}`
                            : "–",
                        ]
                      : []),
                  ].map((value, index) => (
                    <TableCell key={index} className="text-right whitespace-nowrap tabular-nums">
                      {value}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}

export function Analytics() {
  const { period, picker } = usePeriod();
  const { data, error, refetch, isPlaceholderData } = useAnalytics(period);
  return (
    <>
      {picker}
      {error ? (
        <ErrorState error={error} onRetry={() => void refetch()} />
      ) : !data ? (
        <ListSkeleton />
      ) : data.totals.succeeded + data.totals.failed + data.totals.other === 0 ? (
        <EmptyState icon={ChartNoAxesColumn} title="No runs in this period">
          Statistics appear after the first run of an agent or a workflow. Runs of experiments are
          not included.
        </EmptyState>
      ) : (
        <div className="space-y-8" aria-busy={isPlaceholderData}>
          {data.totals.lost_spans > 0 && (
            <p role="note" className="rounded-lg border border-warning/40 p-4 text-sm">
              {formatNumber(data.totals.lost_spans)}{" "}
              {data.totals.lost_spans === 1 ? "operation" : "operations"} could not be recorded, so
              some traces are incomplete. The runs themselves were not affected.
            </p>
          )}
          <Totals totals={data.totals} />
          <TrendChart daily={data.daily} />
          <Breakdown
            title="Agents"
            counted="Runs"
            groups={data.agents}
            href={({ id }) => tracesHref(period, { agent_id: id! })}
          />
          <Breakdown
            title="Workflows"
            counted="Runs"
            groups={data.workflows}
            href={({ id }) => tracesHref(period, { workflow_id: id! })}
          />
          <Breakdown
            title="Models"
            counted="Calls"
            groups={data.models}
            href={({ name }) => tracesHref(period, { model: name })}
          />
          <Breakdown
            title="Tools"
            counted="Calls"
            groups={data.tools}
            href={({ name }) => tracesHref(period, { tool: name })}
          />
          <p className="text-sm text-muted-foreground">
            Days begin and end in your time zone. Durations leave out the time a run waited for an
            approval. Runs of experiments and calls outside of runs, such as indexing a document, are
            not included, because they say nothing about how your agents do in daily use. They cost
            money all the same, so they count under{" "}
            <Link href="/usage" className="underline underline-offset-4 hover:text-foreground">
              Usage and Billing
            </Link>
            , and its totals can be higher.
          </p>
        </div>
      )}
    </>
  );
}
