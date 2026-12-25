"use client";

import { Bot, ListTree, Workflow } from "lucide-react";
import Link from "next/link";

import { TraceFilters } from "@/components/observability/trace-filters";
import { MockBadge, StatusLabel } from "@/components/run-status";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  formatCost,
  formatDate,
  formatDuration,
  formatNumber,
  formatRelative,
} from "@/lib/format";
import { FILTERS, useTraces, type TraceSummary } from "@/lib/observability";
import { useFilters } from "@/lib/use-filters";

function TraceTable({ traces }: { traces: TraceSummary[] }) {
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Input</TableHead>
            <TableHead>Agent or workflow</TableHead>
            <TableHead>Status</TableHead>
            <TableHead className="text-right">Active time</TableHead>
            <TableHead className="text-right">Tokens</TableHead>
            <TableHead className="text-right">Cost</TableHead>
            <TableHead className="text-right">Started</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {traces.map((trace) => {
            const Icon = trace.kind === "agent" ? Bot : Workflow;
            return (
              <TableRow key={trace.run_id} className="relative">
                <TableCell className="max-w-64">
                  {/* The link covers the row, so the whole row is one target. */}
                  <Link
                    href={`/observability/traces/${trace.trace_id}`}
                    className="block truncate outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring focus-visible:after:ring-inset"
                  >
                    {trace.input_preview === "{}" ? "No input" : trace.input_preview}
                  </Link>
                </TableCell>
                <TableCell className="text-muted-foreground">
                  <span className="flex max-w-52 items-center gap-1.5">
                    <Icon className="size-4 shrink-0" role="img" aria-label={trace.kind} />
                    <span className="truncate">{trace.name}</span>
                    <span className="font-mono text-xs">v{trace.version}</span>
                  </span>
                </TableCell>
                <TableCell>
                  <span className="flex items-center gap-2">
                    <StatusLabel status={trace.status} className="whitespace-nowrap" />
                    {trace.is_mock && <MockBadge />}
                  </span>
                  {trace.error_code && (
                    <span className="mt-0.5 block font-mono text-xs text-muted-foreground">
                      {trace.error_code}
                    </span>
                  )}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {formatDuration(trace.duration_ms)}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {formatNumber(trace.input_tokens + trace.output_tokens)}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {trace.finished_at ? formatCost(trace.cost_usd) : "–"}
                </TableCell>
                <TableCell
                  className="text-right whitespace-nowrap text-muted-foreground"
                  title={formatDate(trace.created_at)}
                >
                  {formatRelative(trace.created_at)}
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}

export function TraceList() {
  const { params, change } = useFilters();
  const search = new URLSearchParams(params);
  search.delete("tab");
  search.delete("days");
  const traces = useTraces(search);
  const found = traces.data?.pages.flatMap((page) => page.items) ?? [];
  const filtered = FILTERS.some((name) => params.get(name));
  return (
    <>
      <TraceFilters params={params} change={change} />
      {params.get("experiment_id") && (
        <p className="mb-4 text-sm text-muted-foreground">
          These are the runs of one experiment.{" "}
          <Link
            href={`/evaluation/experiments/${params.get("experiment_id")}`}
            className="underline underline-offset-4 hover:text-foreground"
          >
            Open the experiment
          </Link>
        </p>
      )}
      {traces.error ? (
        <ErrorState error={traces.error} onRetry={() => void traces.refetch()} />
      ) : !traces.data ? (
        <ListSkeleton />
      ) : found.length === 0 ? (
        <EmptyState
          icon={ListTree}
          title={filtered ? "No trace matches these filters" : "No runs in this period"}
        >
          {filtered
            ? "Text is searched only in what you may read. A longer period may find more."
            : "Every run of an agent or a workflow leaves a trace here. Traces of experiments open from their results."}
        </EmptyState>
      ) : (
        <div aria-busy={traces.isPlaceholderData}>
          <TraceTable traces={found} />
          <div className="mt-3 flex items-center justify-end gap-3 text-sm">
            <span role="status" className="text-muted-foreground tabular-nums">
              {formatNumber(found.length)} {found.length === 1 ? "trace" : "traces"}
              {traces.hasNextPage && " so far"}
            </span>
            {traces.hasNextPage && (
              <Button
                variant="outline"
                disabled={traces.isFetchingNextPage}
                onClick={() => void traces.fetchNextPage()}
              >
                Load more
              </Button>
            )}
          </div>
        </div>
      )}
    </>
  );
}
