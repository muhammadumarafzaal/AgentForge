"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { ErrorState, ListSkeleton } from "@/components/states";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api, type AuditLog, type Page } from "@/lib/api";
import { formatDate } from "@/lib/format";

export function AuditLogSettings() {
  const [offset, setOffset] = useState(0);
  const logs = useQuery({
    queryKey: ["audit-logs", offset],
    queryFn: () =>
      api.get<Page<AuditLog>>(
        `/organizations/current/audit-logs?limit=${PAGE_SIZE}&offset=${offset}`,
      ),
    placeholderData: (previous) => previous,
  });
  if (logs.error) return <ErrorState error={logs.error} onRetry={() => void logs.refetch()} />;
  if (!logs.data) return <ListSkeleton />;
  return (
    <>
      <div className="overflow-x-auto rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Action</TableHead>
              <TableHead>By</TableHead>
              <TableHead>Details</TableHead>
              <TableHead className="text-right">Time</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {logs.data.items.map((entry) => (
              <TableRow key={entry.id}>
                <TableCell className="font-mono text-[13px]">{entry.action}</TableCell>
                <TableCell>{entry.actor_name ?? "Deleted user"}</TableCell>
                <TableCell className="max-w-md truncate text-muted-foreground">
                  {Object.entries(entry.details)
                    .map(([key, value]) => `${key}: ${String(value)}`)
                    .join(", ")}
                </TableCell>
                <TableCell className="text-right whitespace-nowrap text-muted-foreground">
                  {formatDate(entry.created_at)}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <Pagination offset={offset} total={logs.data.total} onChange={setOffset} />
    </>
  );
}
