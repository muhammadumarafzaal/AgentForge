"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type ReactNode } from "react";

import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { MockBadge, StatusLabel } from "@/components/run-status";
import { ErrorState, ListSkeleton } from "@/components/states";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api, type Page, type WorkflowRunSummary } from "@/lib/api";
import { formatCost, formatDate, formatDuration, formatNumber, formatRelative } from "@/lib/format";

export function WorkflowRuns({
  filter,
  empty,
}: {
  /** Which runs to list, as a query of the API. */
  filter: `workflow_id=${string}` | `deployment_id=${string}`;
  empty: ReactNode;
}) {
  const [offset, setOffset] = useState(0);
  const runs = useQuery({
    queryKey: ["workflow-runs", "list", filter, offset],
    queryFn: () =>
      api.get<Page<WorkflowRunSummary>>(
        `/workflow-runs?${filter}&limit=${PAGE_SIZE}&offset=${offset}`,
      ),
    placeholderData: (previous) => previous,
    refetchInterval: ({ state }) =>
      state.data?.items.some((run) => run.finished_at === null) ? 3000 : 5000,
  });
  if (runs.error) return <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />;
  if (!runs.data) return <ListSkeleton />;
  if (runs.data.items.length === 0)
    return empty;
  return (
    <>
      <div className="overflow-x-auto rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Started</TableHead>
              <TableHead>Version</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Active time</TableHead>
              <TableHead className="text-right">Tokens</TableHead>
              <TableHead className="text-right">Cost</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {runs.data.items.map((run) => (
              <TableRow key={run.id} className="relative">
                <TableCell title={formatDate(run.created_at)}>
                  {/* The link covers the row, so the whole row is one target. */}
                  <Link
                    href={`/workflows/runs/${run.id}`}
                    className="whitespace-nowrap outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring focus-visible:after:ring-inset"
                  >
                    {formatRelative(run.created_at)}
                  </Link>
                </TableCell>
                <TableCell className="font-mono text-xs">v{run.version}</TableCell>
                <TableCell>
                  <span className="flex items-center gap-2">
                    <StatusLabel status={run.status} />
                    {run.is_mock && <MockBadge />}
                  </span>
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {run.finished_at ? formatDuration(run.active_ms) : "–"}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {formatNumber(run.input_tokens + run.output_tokens)}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {run.finished_at ? formatCost(run.cost_usd) : "–"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <Pagination offset={offset} total={runs.data.total} onChange={setOffset} />
    </>
  );
}
