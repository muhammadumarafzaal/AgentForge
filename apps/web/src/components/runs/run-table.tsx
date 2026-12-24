import Link from "next/link";

import { MockBadge, StatusLabel } from "@/components/run-status";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { RunSummary } from "@/lib/api";
import {
  formatCost,
  formatDate,
  formatDuration,
  formatNumber,
  formatRelative,
  runDuration,
} from "@/lib/format";

export function RunTable({ runs, showAgent = true }: { runs: RunSummary[]; showAgent?: boolean }) {
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Input</TableHead>
            {showAgent && <TableHead>Agent</TableHead>}
            <TableHead>Status</TableHead>
            <TableHead className="text-right">Duration</TableHead>
            <TableHead className="text-right">Tokens</TableHead>
            <TableHead className="text-right">Cost</TableHead>
            <TableHead className="text-right">Started</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {runs.map((run) => (
            <TableRow key={run.id} className="relative">
              <TableCell className="max-w-64">
                {/* The link covers the row, so the whole row is one target. */}
                <Link
                  href={`/runs/${run.id}`}
                  className="block truncate outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring focus-visible:after:ring-inset"
                >
                  {run.input_preview}
                </Link>
              </TableCell>
              {showAgent && (
                <TableCell className="max-w-44 truncate text-muted-foreground">
                  {run.agent_name} <span className="font-mono text-xs">v{run.version}</span>
                </TableCell>
              )}
              <TableCell>
                <span className="flex items-center gap-2">
                  <StatusLabel status={run.status} />
                  {run.is_mock && <MockBadge />}
                </span>
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatDuration(runDuration(run))}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatNumber(run.input_tokens + run.output_tokens)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {run.finished_at ? formatCost(run.cost_usd) : "–"}
              </TableCell>
              <TableCell
                className="text-right whitespace-nowrap text-muted-foreground"
                title={formatDate(run.created_at)}
              >
                {formatRelative(run.created_at)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
