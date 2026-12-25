import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import {
  api,
  type Approval,
  type ApprovalStatus,
  type NodeStatus,
  type Page,
  type WorkflowRun,
  type WorkflowVersion,
} from "./api";
import { followEvents } from "./run-events";

export const useWorkflowVersion = (id: string | undefined) =>
  useQuery({
    queryKey: ["workflow-version", id],
    queryFn: () => api.get<WorkflowVersion>(`/workflow-versions/${id}`),
    enabled: Boolean(id),
    staleTime: Infinity, // Versions never change.
    // A newer version must not take the editor away while it loads.
    placeholderData: (previous) => previous,
  });

/**
 * Run a task again for every request, but never twice at once: requests made while it runs share
 * one more run. A replayed event log would otherwise reload its page once for each event.
 */
export function coalesce(task: () => Promise<unknown>): () => Promise<void> {
  let wanted = false;
  let running = false;
  return async () => {
    wanted = true;
    if (running) return;
    running = true;
    try {
      while (wanted) {
        wanted = false;
        await task();
      }
    } finally {
      running = false;
    }
  };
}

/** A run, reloaded whenever its event stream reports something. */
export function useWorkflowRun(id: string | null) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["workflow-runs", id],
    queryFn: () => api.get<WorkflowRun>(`/workflow-runs/${id}`),
    enabled: Boolean(id),
    // The stream is what keeps this current. This covers a lost connection.
    refetchInterval: ({ state }) => (state.data && !state.data.finished_at ? 5000 : false),
  });
  const active = query.data !== undefined && query.data.finished_at === null;
  useEffect(() => {
    if (!id || !active) return;
    const abort = new AbortController();
    const reload = coalesce(async () => {
      if (!abort.signal.aborted)
        await queryClient.invalidateQueries({ queryKey: ["workflow-runs", id] });
    });
    void followEvents(`/workflow-runs/${id}/events`, abort.signal, (event) => {
      void reload();
      if (event.type === "approval.requested")
        void queryClient.invalidateQueries({ queryKey: ["approvals"] });
      if (event.type.startsWith("run."))
        void queryClient.invalidateQueries({ queryKey: ["workflow-runs", "list"] });
    });
    return () => abort.abort();
  }, [id, active, queryClient]);
  return query;
}

/** The state of each node, taken from its latest attempt. */
export const nodeStatuses = (run: WorkflowRun | undefined): Map<string, NodeStatus> =>
  new Map(run?.node_executions.map((execution) => [execution.node_id, execution.status]));

export type ApprovalFilter = {
  status?: ApprovalStatus;
  agent_run_id?: string;
  workflow_run_id?: string;
  limit?: number;
  offset?: number;
};

export function useApprovals(filter: ApprovalFilter, options: { interval?: number } = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filter))
    if (value !== undefined) params.set(key, String(value));
  return useQuery({
    queryKey: ["approvals", params.toString()],
    queryFn: () => api.get<Page<Approval>>(`/approvals?${params}`),
    placeholderData: (previous) => previous,
    refetchInterval: options.interval,
  });
}
