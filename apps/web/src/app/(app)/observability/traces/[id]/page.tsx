"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useRef, type ReactNode } from "react";

import { CopyButton } from "@/components/copy-field";
import { AddToDataset } from "@/components/evaluation/add-to-dataset";
import { SpanDetail } from "@/components/observability/span-detail";
import { Waterfall } from "@/components/observability/waterfall";
import { MockBadge, StatusLabel } from "@/components/run-status";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { buttonVariants } from "@/components/ui/button";
import { api, type Run } from "@/lib/api";
import { formatCost, formatDate, formatDuration, formatNumber } from "@/lib/format";
import { useTrace, type Trace } from "@/lib/observability";
import { useSession } from "@/lib/session";
import { cn } from "cn";

const link = "underline underline-offset-4 hover:text-foreground";

function Notices({ trace }: { trace: Trace }) {
  const lost = trace.spans
    .filter((span) => span.kind === "lost")
    .reduce((sum, span) => sum + Number(span.attributes.count), 0);
  const notices = [
    trace.output_hidden &&
      "This run used documents or personal memory that you may not read. You see its operations and their durations, but not what they read or produced.",
    lost > 0 &&
      `${formatNumber(lost)} ${lost === 1 ? "operation" : "operations"} of this run could not be recorded. The run itself was not affected.`,
    trace.truncated && "This run has more operations than one trace can show. The first ones are here.",
  ].filter(Boolean);
  return notices.map((notice) => (
    <p key={String(notice)} role="note" className="rounded-lg border p-4 text-sm text-muted-foreground">
      {notice}
    </p>
  ));
}

/** The dialog needs the answer and the tool calls, which are not part of a trace. */
function AddRunToDataset({ runId }: { runId: string }) {
  const run = useQuery({
    queryKey: ["runs", runId],
    queryFn: () => api.get<Run>(`/agent-runs/${runId}`),
  });
  return run.data ? <AddToDataset run={run.data} /> : null;
}

function TraceView({ trace, now }: { trace: Trace; now: number }) {
  const requested = useSearchParams().get("span");
  const detail = useRef<HTMLDivElement>(null);
  const selected = trace.spans.find(({ id }) => id === requested) ?? trace.spans[0];
  const { can } = useSession();
  const agent = trace.kind === "agent";
  const owner = `/${agent ? "agents" : "workflows"}/${trace.resource_id}`;
  const facts: [string, ReactNode][] = [
    ["Status", <StatusLabel key="status" status={trace.status} />],
    ["Active time", formatDuration(trace.duration_ms)],
    ["Tokens", `${formatNumber(trace.input_tokens)} in, ${formatNumber(trace.output_tokens)} out`],
    ["Cost", trace.finished_at ? formatCost(trace.cost_usd) : "–"],
    ["Operations", formatNumber(trace.spans.length)],
    ["Started", formatDate(trace.started_at ?? trace.created_at)],
  ];
  const select = (id: string, how: "pointer" | "keyboard") => {
    const url = new URL(window.location.href);
    url.searchParams.set("span", id);
    // Part of the address, so a link leads to the same span. No navigation is needed for that.
    window.history.replaceState(null, "", url);
    // On a narrow screen the detail is below the tree.
    if (how === "pointer" && window.matchMedia("(max-width: 1023px)").matches)
      requestAnimationFrame(() => detail.current?.scrollIntoView({ block: "start" }));
  };
  return (
    <>
      <PageHeader
        title={
          <span className="flex items-center gap-3">
            <Link href={owner} className="truncate hover:underline">
              {trace.name}
            </Link>
            <Link
              href={`${owner}?tab=versions`}
              className="font-mono text-sm font-normal text-muted-foreground hover:underline"
              aria-label={`Version ${trace.version}`}
            >
              v{trace.version}
            </Link>
            {trace.is_mock && <MockBadge />}
          </span>
        }
        description={
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs break-all">Trace {trace.trace_id}</span>
            <CopyButton value={trace.trace_id} label="Copy trace id" />
            {trace.experiment_id && (
              <Link href={`/evaluation/experiments/${trace.experiment_id}`} className={link}>
                Part of an experiment
              </Link>
            )}
          </span>
        }
        actions={
          <span className="flex flex-wrap gap-2">
            {agent && trace.finished_at && can("evaluations:write") && (
              <AddRunToDataset runId={trace.run_id} />
            )}
            <Link
              href={`/observability?range=30d&${
                trace.experiment_id
                  ? `experiment_id=${trace.experiment_id}`
                  : agent
                  ? `agent_id=${trace.resource_id}&agent_version_id=${trace.version_id}`
                  : `workflow_id=${trace.resource_id}&workflow_version_id=${trace.version_id}`
              }`}
              className={cn(buttonVariants({ variant: "outline" }))}
            >
              {trace.experiment_id ? "Traces of this experiment" : "Traces of this version"}
            </Link>
            <Link
              href={agent ? `/runs/${trace.run_id}` : `/workflows/runs/${trace.run_id}`}
              className={cn(buttonVariants({ variant: "outline" }))}
            >
              Open run
            </Link>
          </span>
        }
      />
      <div className="space-y-6">
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-3 lg:grid-cols-6">
          {facts.map(([label, value]) => (
            <div key={label} className="bg-card px-4 py-3">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="mt-1 text-sm">{value}</dd>
            </div>
          ))}
        </dl>
        <Notices trace={trace} />
        <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_22rem]">
          <Waterfall spans={trace.spans} now={now} selected={selected.id} onSelect={select} />
          <div ref={detail} className="min-w-0 lg:sticky lg:top-4">
            <SpanDetail key={selected.id} trace={trace} span={selected} />
          </div>
        </div>
        <p className="text-sm text-muted-foreground">
          <Link href="/observability" className={link}>
            All traces
          </Link>
        </p>
      </div>
    </>
  );
}

function TracePage() {
  const { id } = useParams<{ id: string }>();
  const query = useTrace(id);
  if (query.error) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  if (!query.data) return <ListSkeleton />;
  return <TraceView trace={query.data} now={query.dataUpdatedAt} />;
}

export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <TracePage />
    </Suspense>
  );
}
