"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import type { ReactNode } from "react";
import { toast } from "sonner";

import { PendingApprovals } from "@/components/approvals/approval-card";
import { AddToDataset } from "@/components/evaluation/add-to-dataset";
import { Citations } from "@/components/knowledge/citations";
import { MockBadge, StatusLabel } from "@/components/run-status";
import { Timeline } from "@/components/runs/timeline";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { api, errorMessage, type Run } from "@/lib/api";
import { formatCost, formatDuration, formatNumber, formatShortDate, runDuration } from "@/lib/format";
import { useSession } from "@/lib/session";

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h2 className="mb-2 font-medium">{title}</h2>
      {children}
    </section>
  );
}

const text = "rounded-lg border bg-card p-4 text-sm leading-relaxed break-words whitespace-pre-wrap";

export default function RunPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useSession();
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["runs", id],
    queryFn: () => api.get<Run>(`/agent-runs/${id}`),
    refetchInterval: ({ state }) => (state.data && !state.data.finished_at ? 1000 : false),
  });
  const cancel = useMutation({
    mutationFn: () => api.post(`/agent-runs/${id}/cancel`),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["runs"] }),
    onError: (error) => toast.error(errorMessage(error)),
  });
  if (query.error) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  if (!query.data) return <ListSkeleton />;
  const run = query.data;
  const facts: [string, ReactNode][] = [
    ["Status", <StatusLabel key="status" status={run.status} />],
    ["Duration", formatDuration(runDuration(run))],
    ["Tokens", `${formatNumber(run.input_tokens)} in, ${formatNumber(run.output_tokens)} out`],
    ["Cost", run.finished_at ? formatCost(run.cost_usd) : "–"],
    ["Steps", run.iterations],
    ["Created", formatShortDate(run.created_at)],
  ];
  return (
    <>
      <PageHeader
        title={
          <span className="flex items-center gap-3">
            <Link href={`/agents/${run.agent_id}`} className="truncate hover:underline">
              {run.agent_name}
            </Link>
            <span className="font-mono text-sm font-normal text-muted-foreground">
              v{run.version}
            </span>
            {run.is_mock && <MockBadge />}
          </span>
        }
        description={
          <>
            <Link
              href={`/observability/traces/${run.trace_id}`}
              className="font-mono text-xs hover:underline"
            >
              Trace {run.trace_id}
            </Link>
            {run.deployment_id && (
              <>
                {" · "}
                <Link href={`/deployments/${run.deployment_id}`} className="hover:underline">
                  Called through a deployment
                </Link>
              </>
            )}
            {run.experiment_id && (
              <>
                {" · "}
                <Link
                  href={`/evaluation/experiments/${run.experiment_id}`}
                  className="hover:underline"
                >
                  Part of an experiment
                </Link>
              </>
            )}
          </>
        }
        actions={
          run.finished_at
            ? can("evaluations:write") && <AddToDataset run={run} />
            : can("agents:run") && (
                <Button
                  variant="outline"
                  disabled={cancel.isPending}
                  onClick={() => cancel.mutate()}
                >
                  Stop run
                </Button>
              )
        }
      />
      <div className="space-y-8">
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-3 lg:grid-cols-6">
          {facts.map(([label, value]) => (
            <div key={label} className="bg-card px-4 py-3">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="mt-1 text-sm">{value}</dd>
            </div>
          ))}
        </dl>
        {run.error_message && (
          <div role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm">
            <p className="text-destructive">{run.error_message}</p>
            <p className="mt-1 font-mono text-xs text-muted-foreground">{run.error_code}</p>
          </div>
        )}
        {run.status === "waiting_approval" && <PendingApprovals run={{ agent_run_id: run.id }} />}
        {run.workflow_run_id && (
          <p className="text-sm text-muted-foreground">
            Started by a workflow.{" "}
            <Link
              href={`/workflows/runs/${run.workflow_run_id}`}
              className="underline underline-offset-4 hover:text-foreground"
            >
              Open the workflow run
            </Link>
          </p>
        )}
        <Block title="Input">
          <p className={text}>{run.input}</p>
        </Block>
        {run.output && (
          <Block title="Output">
            <p className={text}>{run.output}</p>
          </Block>
        )}
        {run.output_hidden && (
          <p className="rounded-lg border p-4 text-sm text-muted-foreground">
            The output, tool data and passages of this run are hidden. It used documents or personal
            memory that you may not read.
          </p>
        )}
        {run.citations.length > 0 && (
          <Block title="Passages found">
            <Citations citations={run.citations} />
          </Block>
        )}
        <Block title="Timeline">
          <Timeline run={run} />
        </Block>
      </div>
    </>
  );
}
