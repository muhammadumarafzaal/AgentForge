"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { CopyButton } from "@/components/copy-field";
import { SPAN_KINDS, SpanStatusLabel } from "@/components/observability/labels";
import { Payload } from "@/components/runs/run-steps";
import { ErrorState } from "@/components/states";
import { Skeleton } from "@/components/ui/skeleton";
import { formatCost, formatDuration, formatNumber } from "@/lib/format";
import { spanDuration, useSpan, type Span, type Trace } from "@/lib/observability";

const link = "underline underline-offset-4 hover:text-foreground";
const show = (value: unknown) =>
  typeof value === "string" ? value : JSON.stringify(value, null, 2);

function Content({ trace, span }: { trace: Trace; span: Span }) {
  const { data, error, refetch } = useSpan(trace.trace_id, span);
  if (error) return <ErrorState error={error} onRetry={() => void refetch()} />;
  if (!data) return <Skeleton className="h-16 w-full" />;
  return (
    <>
      <dl className="space-y-3">
        {data.input !== null && <Payload label="Input" value={show(data.input)} />}
        {data.output !== null && <Payload label="Output" value={show(data.output)} />}
      </dl>
      {data.content_hidden ? (
        <p className="text-sm text-muted-foreground">
          What this operation read and produced is hidden. The run used documents or personal memory
          that you may not read.
        </p>
      ) : (
        span.kind === "model" && (
          <p className="text-xs text-muted-foreground">
            A model call repeats the conversation so far, so it is not stored again. The input of
            the run and its tool calls show it.
          </p>
        )
      )}
    </>
  );
}

export function SpanDetail({ trace, span }: { trace: Trace; span: Span }) {
  const { label, icon: Icon } = SPAN_KINDS[span.kind];
  const offset = Date.parse(span.started_at) - Date.parse(trace.spans[0].started_at);
  const facts: [string, ReactNode][] = [
    ["Started", `${formatDuration(Math.max(0, offset))} after the start`],
    ["Duration", span.ended_at ? formatDuration(spanDuration(span)) : "Not finished"],
  ];
  if (span.input_tokens !== null)
    facts.push([
      "Tokens",
      `${formatNumber(span.input_tokens)} in` +
        (span.output_tokens === null ? "" : `, ${formatNumber(span.output_tokens)} out`),
    ]);
  if (span.cost_usd !== null || span.cost_unknown)
    facts.push(["Cost", span.cost_unknown ? "Unknown, no price is set" : formatCost(span.cost_usd)]);
  const attributes = Object.entries(span.attributes);
  return (
    <section
      aria-label="Selected operation"
      className="scroll-mt-4 space-y-4 rounded-lg border bg-card p-4"
    >
      <header className="space-y-1.5">
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <Icon className="size-4" aria-hidden /> {label}
        </p>
        <h2 className="font-medium break-words">{span.name}</h2>
        <SpanStatusLabel status={span.status} />
      </header>
      {(span.error_message || span.error_code) && (
        <div className="rounded-md border border-destructive/40 p-3 text-sm">
          {span.error_message && (
            <p className="break-words text-destructive">{span.error_message}</p>
          )}
          <p className="font-mono text-xs text-muted-foreground">{span.error_code}</p>
        </div>
      )}
      <dl className="grid grid-cols-2 gap-3 text-sm">
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt className="text-xs text-muted-foreground">{name}</dt>
            <dd className="mt-0.5">{value}</dd>
          </div>
        ))}
      </dl>
      {(span.agent_run_id || span.approval_id) && (
        <p className="flex flex-wrap gap-4 text-sm text-muted-foreground">
          {span.agent_run_id && (
            <Link href={`/runs/${span.agent_run_id}`} className={link}>
              Open the agent run
            </Link>
          )}
          {span.approval_id && (
            <Link href="/approvals" className={link}>
              Open approvals
            </Link>
          )}
        </p>
      )}
      {span.kind !== "lost" && <Content trace={trace} span={span} />}
      {attributes.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring">
            Attributes ({attributes.length})
          </summary>
          <dl className="mt-2 space-y-1.5 font-mono text-xs">
            {attributes.map(([name, value]) => (
              <div key={name}>
                <dt className="text-muted-foreground">{name}</dt>
                <dd className="break-words">{show(value)}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
      <p className="flex items-center justify-between gap-2 border-t pt-3 text-xs text-muted-foreground">
        <span className="font-mono">Span {span.id}</span>
        <CopyButton value={span.id} label="Copy span id" />
      </p>
    </section>
  );
}
