"use client";

import { CircleCheck } from "lucide-react";
import Link from "next/link";

import { tracesHref, usePeriod } from "@/components/observability/period";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDate, formatNumber, formatRelative } from "@/lib/format";
import { useErrorGroups, type ErrorGroup } from "@/lib/observability";

const SOURCES: Record<ErrorGroup["source"], string> = {
  run: "Failed run",
  model: "Model call",
  tool: "Tool call",
};

export function Errors() {
  const { period, picker } = usePeriod();
  const { data, error, refetch, isPlaceholderData } = useErrorGroups(period);
  return (
    <>
      {picker}
      {error ? (
        <ErrorState error={error} onRetry={() => void refetch()} />
      ) : !data ? (
        <ListSkeleton />
      ) : data.length === 0 ? (
        <EmptyState icon={CircleCheck} title="No errors in this period" />
      ) : (
        <div aria-busy={isPlaceholderData}>
          <p className="mb-3 text-sm text-muted-foreground">
            The most frequent problems. Names, numbers and ids are replaced, so the same problem is
            one row. A run that fails because of a model appears as both.
          </p>
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Problem</TableHead>
                  <TableHead>Where</TableHead>
                  <TableHead className="text-right">Count</TableHead>
                  <TableHead className="text-right">Last seen</TableHead>
                  <TableHead>
                    <span className="sr-only">Traces</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.map((group) => (
                  <TableRow key={`${group.source}${group.code}${group.message}`}>
                    <TableCell className="min-w-64 whitespace-normal">
                      <span className="block font-mono text-xs text-destructive">
                        {group.code ?? "unknown"}
                      </span>
                      <span className="mt-0.5 line-clamp-3 break-words">
                        {group.message ?? (
                          <span className="text-muted-foreground">
                            The message is hidden. It belongs to runs that used documents or
                            personal memory that you may not read.
                          </span>
                        )}
                      </span>
                    </TableCell>
                    <TableCell className="text-muted-foreground">{SOURCES[group.source]}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {formatNumber(group.count)}
                    </TableCell>
                    <TableCell
                      className="text-right text-muted-foreground"
                      title={formatDate(group.last_seen_at)}
                    >
                      {formatRelative(group.last_seen_at)}
                    </TableCell>
                    <TableCell className="text-right">
                      <span className="flex justify-end gap-3">
                        <Link
                          href={`/observability/traces/${group.trace_id}`}
                          className="underline underline-offset-4"
                        >
                          Latest trace
                        </Link>
                        {group.code && (
                          <Link
                            href={tracesHref(period, { error_code: group.code })}
                            className="underline underline-offset-4"
                          >
                            All with this code
                          </Link>
                        )}
                      </span>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </div>
      )}
    </>
  );
}
