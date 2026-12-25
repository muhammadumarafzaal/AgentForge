"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { ErrorState, ListSkeleton } from "@/components/states";
import { api, type Page } from "@/lib/api";
import type { Thread, ThreadDetail } from "@/lib/knowledge";

export const useThreads = (agentId: string) =>
  useQuery({
    queryKey: ["threads", "list", agentId],
    queryFn: () => api.get<Page<Thread>>(`/threads?agent_id=${agentId}&limit=20`),
  });

/** What was said before the current run. */
export function EarlierTurns({ threadId, runId }: { threadId: string; runId: string | null }) {
  const thread = useQuery({
    // The run is part of the key because starting one moves the run before it into the past.
    queryKey: ["threads", threadId, runId],
    queryFn: () => api.get<ThreadDetail>(`/threads/${threadId}`),
    placeholderData: (previous) => previous,
  });
  if (thread.error)
    return <ErrorState error={thread.error} onRetry={() => void thread.refetch()} />;
  if (thread.isPending && runId === null)
    return (
      <div className="border-b p-4">
        <ListSkeleton rows={2} />
      </div>
    );
  const turns = thread.data?.turns.filter((turn) => turn.id !== runId) ?? [];
  if (turns.length === 0) return null;
  return (
    <ol aria-label="Earlier turns" className="divide-y border-b">
      {turns.map((turn) => (
        <li key={turn.id} className="space-y-2 px-4 py-3 text-sm">
          <p className="font-medium break-words whitespace-pre-wrap">{turn.input}</p>
          {turn.status === "succeeded" ? (
            <p className="leading-relaxed break-words whitespace-pre-wrap">{turn.output}</p>
          ) : (
            <p className="text-muted-foreground">
              {turn.error_message ?? "This run did not finish."} The agent does not see this
              message.
            </p>
          )}
          <Link
            href={`/runs/${turn.id}`}
            className="inline-block text-xs text-muted-foreground underline-offset-4 hover:underline"
          >
            Details
          </Link>
        </li>
      ))}
    </ol>
  );
}
