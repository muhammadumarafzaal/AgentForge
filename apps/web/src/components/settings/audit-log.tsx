"use client";

import { useMutation, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api, errorMessage, request, type AuditLog, type Member, type Page } from "@/lib/api";
import { formatDate } from "@/lib/format";

const ALL = "all";
const AREAS = [
  { value: ALL, label: "All actions" },
  { value: "agent", label: "Agents" },
  { value: "deployment", label: "Deployments" },
  { value: "api_key", label: "API keys" },
  { value: "webhook", label: "Webhooks" },
  { value: "limits", label: "Limits" },
  { value: "provider", label: "Model providers" },
  { value: "model", label: "Model prices" },
  { value: "mcp_server", label: "MCP servers" },
  { value: "mcp_tool", label: "MCP tools" },
  { value: "member", label: "Members" },
  { value: "invitation", label: "Invitations" },
  { value: "workspace", label: "Workspaces" },
  { value: "project", label: "Projects" },
  { value: "organization", label: "Organization" },
];
const PERIODS = [
  { value: ALL, label: "Any time" },
  { value: "1", label: "Last 24 hours" },
  { value: "7", label: "Last 7 days" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
];
const EVERYONE = { value: ALL, label: "Everyone" };

const daysAgo = (days: string) =>
  days === ALL ? "" : new Date(Date.now() - Number(days) * 86_400_000).toISOString();

function Entries({
  logs,
  offset,
  onPage,
}: {
  logs: UseQueryResult<Page<AuditLog>>;
  offset: number;
  onPage: (offset: number) => void;
}) {
  if (logs.error) return <ErrorState error={logs.error} onRetry={() => void logs.refetch()} />;
  if (!logs.data) return <ListSkeleton />;
  if (logs.data.total === 0)
    return (
      <p className="rounded-lg border border-dashed px-6 py-12 text-center text-sm text-muted-foreground">
        No entries match these filters.
      </p>
    );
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
                <TableCell>{entry.actor_name ?? "System or deleted user"}</TableCell>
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
      <Pagination offset={offset} total={logs.data.total} onChange={onPage} />
    </>
  );
}

async function download(filter: string) {
  const response = await request(`/organizations/current/audit-logs/export?${filter}`);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = "audit-log.csv";
  link.click();
  URL.revokeObjectURL(url);
}

export function AuditLogSettings() {
  const [offset, setOffset] = useState(0);
  const [area, setArea] = useState(ALL);
  const [actor, setActor] = useState(ALL);
  const [period, setPeriod] = useState({ days: ALL, since: "" });
  const filter = new URLSearchParams({
    ...(area !== ALL && { action: area }),
    ...(actor !== ALL && { actor_id: actor }),
    ...(period.since && { since: period.since }),
  }).toString();
  const members = useQuery({
    queryKey: ["members"],
    queryFn: () => api.get<Member[]>("/organizations/current/members"),
  });
  const logs = useQuery({
    queryKey: ["audit-logs", filter, offset],
    queryFn: () =>
      api.get<Page<AuditLog>>(
        `/organizations/current/audit-logs?limit=${PAGE_SIZE}&offset=${offset}&${filter}`,
      ),
    placeholderData: (previous) => previous,
  });
  const exported = useMutation({
    mutationFn: () => download(filter),
    onError: (error) => void toast.error(errorMessage(error)),
  });
  const filtered =
    <T,>(set: (value: T) => void) =>
    (value: T) => {
      set(value);
      setOffset(0);
    };
  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Picker
          aria-label="Action"
          className="w-44"
          value={area}
          onChange={filtered(setArea)}
          options={AREAS}
        />
        <Picker
          aria-label="Person"
          className="w-44"
          value={actor}
          onChange={filtered(setActor)}
          options={[
            EVERYONE,
            ...(members.data ?? []).map((m) => ({ value: m.user_id, label: m.name })),
          ]}
        />
        <Picker
          aria-label="Period"
          className="w-44"
          value={period.days}
          onChange={filtered((days: string) => setPeriod({ days, since: daysAgo(days) }))}
          options={PERIODS}
        />
        <Button
          variant="outline"
          className="sm:ml-auto"
          disabled={exported.isPending || !logs.data?.total}
          onClick={() => exported.mutate()}
        >
          <Download aria-hidden /> Export as CSV
        </Button>
      </div>
      <Entries logs={logs} offset={offset} onPage={setOffset} />
    </>
  );
}
