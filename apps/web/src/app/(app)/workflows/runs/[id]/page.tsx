"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useMemo, type ReactNode } from "react";

import { MockBadge, StatusLabel } from "@/components/run-status";
import { Payload } from "@/components/runs/run-steps";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { StaticCanvas } from "@/components/workflows/canvas";
import { NodeIcon } from "@/components/workflows/node-icon";
import { RunActions, RunResult, show } from "@/components/workflows/run-result";
import { NodeInfoContext } from "@/components/workflows/studio-context";
import type { NodeExecution } from "@/lib/api";
import { formatCost, formatDuration, formatNumber, formatShortDate } from "@/lib/format";
import type { NodeType } from "@/lib/workflow";
import { nodeStatuses, useWorkflowRun, useWorkflowVersion } from "@/lib/workflow-queries";

function Execution({ execution }: { execution: NodeExecution }) {
  const empty = (value: unknown) =>
    value === null ||
    value === undefined ||
    (typeof value === "object" && Object.keys(value).length === 0);
  const detail: [string, string][] = [];
  if (!empty(execution.input)) detail.push(["Input", show(execution.input)]);
  if (!empty(execution.output)) detail.push(["Output", show(execution.output)]);
  if (execution.error_message)
    detail.push([`Error (${execution.error_code})`, execution.error_message]);
  for (const call of execution.model_invocations ?? [])
    detail.push([
      `Model call to ${call.model}${call.status === "failed" ? " failed" : ""}`,
      call.error_message ??
        `${formatNumber(call.input_tokens)} tokens in, ${formatNumber(call.output_tokens)} out, ` +
          `${formatCost(call.cost_usd)}, ${formatDuration(call.latency_ms)}`,
    ]);
  const notes = [
    execution.visit > 1 && `Round ${execution.visit}`,
    execution.attempt > 1 && `Attempt ${execution.attempt}`,
  ].filter(Boolean);
  return (
    <li>
      <details>
        <summary className="flex cursor-pointer items-center gap-3 px-4 py-2.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
          <NodeIcon
            type={execution.node_type as NodeType}
            className="size-4 shrink-0 text-muted-foreground"
          />
          <span className="min-w-0 flex-1">
            <span className="block truncate font-medium">{execution.node_name}</span>
            {notes.length > 0 && (
              <span className="block text-xs text-muted-foreground">{notes.join(", ")}</span>
            )}
          </span>
          <StatusLabel status={execution.status} className="text-xs sm:text-sm" />
          <span className="hidden w-20 text-right text-muted-foreground tabular-nums sm:block">
            {formatDuration(execution.latency_ms)}
          </span>
        </summary>
        <div className="space-y-3 border-t bg-muted/30 px-4 py-3">
          {detail.length === 0 && (
            <p className="text-sm text-muted-foreground">Nothing was recorded for this step.</p>
          )}
          <dl className="grid gap-3 sm:grid-cols-2">
            {detail.map(([label, value], index) => (
              <Payload key={index} label={label} value={value} />
            ))}
          </dl>
          {execution.agent_run_id && (
            <Link
              href={`/runs/${execution.agent_run_id}`}
              className="text-sm underline underline-offset-4"
            >
              Open the agent run
            </Link>
          )}
        </div>
      </details>
    </li>
  );
}

export default function WorkflowRunPage() {
  const { id } = useParams<{ id: string }>();
  const query = useWorkflowRun(id);
  const version = useWorkflowVersion(query.data?.workflow_version_id);
  const info = useMemo(
    () => ({ statuses: nodeStatuses(query.data), problems: [] }),
    [query.data],
  );
  const error = query.error ?? version.error;
  if (error) return <ErrorState error={error} onRetry={() => void query.refetch()} />;
  if (!query.data) return <ListSkeleton />;
  const run = query.data;
  const facts: [string, ReactNode][] = [
    ["Status", <StatusLabel key="status" status={run.status} />],
    ["Active time", run.finished_at ? formatDuration(run.active_ms) : "–"],
    ["Tokens", `${formatNumber(run.input_tokens)} in, ${formatNumber(run.output_tokens)} out`],
    ["Cost", run.finished_at ? formatCost(run.cost_usd) : "–"],
    ["Steps", run.node_executions?.length ?? 0],
    ["Created", formatShortDate(run.created_at)],
  ];
  return (
    <>
      <PageHeader
        title={
          <span className="flex items-center gap-3">
            <Link href={`/workflows/${run.workflow_id}?tab=runs`} className="truncate hover:underline">
              {run.workflow_name}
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
              className="font-mono text-xs break-all hover:underline"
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
          </>
        }
        actions={<RunActions run={run} />}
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
        <RunResult run={run} />
        {version.data && (
          <section aria-label="Workflow" className="hidden h-96 overflow-hidden rounded-lg border md:block">
            <NodeInfoContext value={info}>
              <StaticCanvas definition={version.data.definition} />
            </NodeInfoContext>
          </section>
        )}
        {Object.keys(run.input).length > 0 && (
          <section>
            <h2 className="mb-2 font-medium">Input</h2>
            <dl className="grid gap-3 rounded-lg border bg-card p-4">
              {Object.entries(run.input).map(([name, value]) => (
                <Payload key={name} label={name} value={show(value)} />
              ))}
            </dl>
          </section>
        )}
        <section>
          <h2 className="mb-2 font-medium">Steps</h2>
          {run.node_executions?.length ? (
            <ol className="divide-y rounded-lg border">
              {run.node_executions.map((execution) => (
                <Execution key={execution.id} execution={execution} />
              ))}
            </ol>
          ) : (
            <p className="text-sm text-muted-foreground">No step has started yet.</p>
          )}
        </section>
      </div>
    </>
  );
}
