"use client";

import { useQuery } from "@tanstack/react-query";
import { Activity } from "lucide-react";
import { useState } from "react";

import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { RunTable } from "@/components/runs/run-table";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { api, type Page, type RunSummary } from "@/lib/api";

const STATUSES = [
  { value: "all", label: "Any status" },
  { value: "queued", label: "Queued" },
  { value: "running", label: "Running" },
  { value: "waiting_approval", label: "Waiting for approval" },
  { value: "succeeded", label: "Succeeded" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];

export default function RunsPage() {
  const [status, setStatus] = useState("all");
  const [offset, setOffset] = useState(0);
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (status !== "all") params.set("status", status);
  const runs = useQuery({
    queryKey: ["runs", "list", params.toString()],
    queryFn: () => api.get<Page<RunSummary>>(`/agent-runs?${params}`),
    placeholderData: (previous) => previous,
    refetchInterval: (query) =>
      query.state.data?.items.some((run) => run.finished_at === null) ? 3000 : false,
  });
  return (
    <>
      <PageHeader
        title="Runs"
        actions={
          <Picker
            aria-label="Status"
            className="w-48"
            value={status}
            onChange={(value) => {
              setStatus(value);
              setOffset(0);
            }}
            options={STATUSES}
          />
        }
      />
      {runs.error ? (
        <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />
      ) : !runs.data ? (
        <ListSkeleton />
      ) : runs.data.items.length === 0 ? (
        <EmptyState
          icon={Activity}
          title={status === "all" ? "No runs yet" : "No runs with this status"}
        >
          {status === "all" && "Run an agent from its Test tab."}
        </EmptyState>
      ) : (
        <>
          <RunTable runs={runs.data.items} />
          <Pagination offset={offset} total={runs.data.total} onChange={setOffset} />
        </>
      )}
    </>
  );
}
