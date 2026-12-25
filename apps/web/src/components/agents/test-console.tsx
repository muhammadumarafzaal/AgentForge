"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play, Square } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { PendingApprovals } from "@/components/approvals/approval-card";
import { MockBadge, StatusLabel } from "@/components/run-status";
import { RunSteps } from "@/components/runs/run-steps";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { api, errorMessage, type Agent, type Run } from "@/lib/api";
import { formatCost, formatDuration, formatNumber, runDuration } from "@/lib/format";
import { useRunEvents } from "@/lib/run-events";
import { useSession } from "@/lib/session";

const TERMINAL = ["succeeded", "failed", "cancelled"];

export function TestConsole({ agent, usesMock }: { agent: Agent; usesMock: boolean }) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const [input, setInput] = useState("");
  const [runId, setRunId] = useState<string | null>(null);
  const live = useRunEvents(runId);
  const finished = TERMINAL.includes(live.status);

  const start = useMutation({
    mutationFn: () =>
      api.post<Run>("/agent-runs", {
        agent_id: agent.id,
        agent_version_id: agent.latest_version_id,
        input,
      }),
    onSuccess: (run) => {
      setRunId(run.id);
      void queryClient.invalidateQueries({ queryKey: ["runs"] });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const cancel = useMutation({
    mutationFn: () => api.post(`/agent-runs/${runId}/cancel`),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const result = useQuery({
    queryKey: ["runs", runId],
    queryFn: () => api.get<Run>(`/agent-runs/${runId}`),
    enabled: Boolean(runId) && finished,
  });
  const running = start.isPending || (runId !== null && !finished && !live.connectionLost);
  const canStart = Boolean(input.trim()) && !running;

  if (!can("agents:run"))
    return <p className="text-sm text-muted-foreground">Your role cannot run agents.</p>;

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (canStart) start.mutate();
        }}
      >
        <Label htmlFor="run-input">Message</Label>
        <Textarea
          id="run-input"
          className="mt-2 min-h-36"
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && canStart)
              start.mutate();
          }}
          placeholder="Ask the agent something"
        />
        <div className="mt-3 flex items-center gap-3">
          <Button type="submit" disabled={!canStart}>
            <Play aria-hidden /> Run v{agent.latest_version}
          </Button>
          {running && runId && (
            <Button
              type="button"
              variant="outline"
              disabled={cancel.isPending}
              onClick={() => cancel.mutate()}
            >
              <Square aria-hidden /> Stop
            </Button>
          )}
          <span className="hidden text-xs text-muted-foreground sm:block">Ctrl + Enter</span>
        </div>
        <p className="mt-4 text-sm text-muted-foreground">
          Each run is independent. The agent does not see earlier messages.
        </p>
        {usesMock && (
          <p className="mt-2 text-sm text-muted-foreground">
            This agent uses the mock provider, so no model is called. Send{" "}
            <code className="font-mono text-xs text-foreground">
              {'/tool calculator {"expression": "6 * 7"}'}
            </code>{" "}
            to see a tool call.
          </p>
        )}
      </form>

      <section
        aria-label="Response"
        className="flex min-h-64 flex-col rounded-lg border bg-card"
      >
        {runId === null ? (
          <p className="m-auto px-6 text-center text-sm text-muted-foreground">
            The response appears here as it is generated.
          </p>
        ) : (
          <>
            <div className="flex items-center gap-2 border-b px-4 py-2.5" aria-live="polite">
              <StatusLabel status={live.status} />
              {result.data?.is_mock && <MockBadge />}
              <Link
                href={`/runs/${runId}`}
                className="ml-auto text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
              >
                Run details
              </Link>
            </div>
            <div className="flex-1 space-y-4 p-4">
              <RunSteps steps={live.steps} streaming={!finished} />
              {live.status === "waiting_approval" && (
                <PendingApprovals run={{ agent_run_id: runId }} />
              )}
              {live.error && (
                <p role="alert" className="text-sm text-destructive">
                  {live.error.message}
                </p>
              )}
              {live.connectionLost && (
                <p role="alert" className="text-sm text-warning">
                  The live connection was lost. The run continues; open its details to see the
                  result.
                </p>
              )}
            </div>
            {result.data && (
              <dl className="flex flex-wrap gap-x-6 gap-y-1 border-t px-4 py-2.5 text-xs text-muted-foreground">
                {[
                  ["Duration", formatDuration(runDuration(result.data))],
                  [
                    "Tokens",
                    formatNumber(result.data.input_tokens + result.data.output_tokens),
                  ],
                  ["Cost", formatCost(result.data.cost_usd)],
                  ["Steps", String(result.data.iterations)],
                ].map(([label, value]) => (
                  <div key={label} className="flex gap-1.5">
                    <dt>{label}</dt>
                    <dd className="text-foreground tabular-nums">{value}</dd>
                  </div>
                ))}
              </dl>
            )}
          </>
        )}
      </section>
    </div>
  );
}
