"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Sparkles, Wrench } from "lucide-react";
import { useEffect, useRef } from "react";

import { ProposalCard } from "@/components/assistant/proposal-card";
import { Citations } from "@/components/knowledge/citations";
import { StatusLabel } from "@/components/run-status";
import { Payload, RunSteps } from "@/components/runs/run-steps";
import { Button } from "@/components/ui/button";
import {
  HAND_OVER,
  isFinished,
  threadKey,
  useLiveTurn,
  type AssistantInfo,
  type AssistantKey,
  type AssistantTurn,
} from "@/lib/assistant";
import { formatCost, formatDuration, formatNumber } from "@/lib/format";

type Names = Map<AssistantKey, AssistantInfo>;

/** Which assistants took part. The last one answers. */
function Path({ path, names }: { path: AssistantKey[]; names: Names }) {
  return (
    <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
      <Sparkles className="size-3.5 text-primary" aria-hidden />
      {path.map((key, index) => (
        <span key={index} className="inline-flex items-center gap-1.5">
          {index > 0 && (
            <>
              <ArrowRight className="size-3" aria-hidden />
              <span className="sr-only">handed over to</span>
            </>
          )}
          <span className={index === path.length - 1 ? "font-medium text-foreground" : undefined}>
            {names.get(key)?.name ?? key}
          </span>
        </span>
      ))}
    </p>
  );
}

function Proposals({ ids }: { ids: string[] }) {
  if (ids.length === 0) return null;
  return (
    <ul aria-label="Proposals" className="space-y-3">
      {ids.map((id) => (
        <li key={id}>
          <ProposalCard id={id} />
        </li>
      ))}
    </ul>
  );
}

function ToolCalls({ calls }: { calls: AssistantTurn["tool_calls"] }) {
  const shown = calls.filter((call) => call.tool_name !== HAND_OVER);
  if (shown.length === 0) return null;
  return (
    <details className="rounded-md border bg-muted/40 text-sm">
      <summary className="flex cursor-pointer items-center gap-2 px-3 py-2">
        <Wrench className="size-4 text-muted-foreground" aria-hidden />
        {shown.length === 1 ? "1 tool call" : `${shown.length} tool calls`}
        {shown.some((call) => call.status === "failed") && (
          <span className="ml-auto text-xs text-muted-foreground">
            {shown.filter((call) => call.status === "failed").length} refused or failed
          </span>
        )}
      </summary>
      <ol className="divide-y border-t">
        {shown.map((call) => (
          <li key={call.id}>
            <details className="px-3 py-2">
              <summary className="flex cursor-pointer flex-wrap items-center gap-2">
                <span className="font-mono text-[13px]">{call.tool_name}</span>
                <StatusLabel
                  status={call.status === "succeeded" ? "succeeded" : "failed"}
                  className="ml-auto text-xs"
                />
                <span className="text-xs text-muted-foreground tabular-nums">
                  {formatDuration(call.latency_ms)}
                </span>
              </summary>
              <dl className="space-y-2 pt-2">
                <Payload label="Arguments" value={JSON.stringify(call.arguments, null, 2)} />
                <Payload label="Result" value={call.output} />
              </dl>
            </details>
          </li>
        ))}
      </ol>
    </details>
  );
}

function FinishedTurn({ turn, names }: { turn: AssistantTurn; names: Names }) {
  return (
    <>
      <Path path={turn.path.map((step) => step.assistant)} names={names} />
      <ToolCalls calls={turn.tool_calls} />
      {turn.status === "succeeded" ? (
        <p className="text-sm leading-relaxed break-words whitespace-pre-wrap">{turn.answer}</p>
      ) : turn.status === "cancelled" ? (
        <p className="text-sm text-muted-foreground">You stopped this answer.</p>
      ) : (
        <p role="alert" className="text-sm break-words text-destructive">
          {turn.error_message ?? "This question was not answered."}
        </p>
      )}
      <Proposals ids={turn.proposal_ids} />
      {turn.citations.length > 0 && (
        <div>
          <h3 className="mb-1.5 text-xs text-muted-foreground">Passages found</h3>
          <Citations citations={turn.citations} />
        </div>
      )}
      <p className="text-xs text-muted-foreground tabular-nums">
        {formatNumber(turn.input_tokens + turn.output_tokens)} tokens, cost{" "}
        {turn.cost_usd === null ? "unknown" : formatCost(turn.cost_usd)}
      </p>
    </>
  );
}

function LiveAnswer({ turn, names }: { turn: AssistantTurn; names: Names }) {
  const queryClient = useQueryClient();
  const reload = () => queryClient.invalidateQueries({ queryKey: threadKey(turn.thread_id) });
  const { run, path, proposals } = useLiveTurn(turn, () => void reload());
  const steps = run.steps.filter((step) => step.kind !== "tool" || step.name !== HAND_OVER);
  return (
    <>
      <Path path={path} names={names} />
      <RunSteps steps={steps} streaming={!run.connectionLost} />
      {steps.length === 0 && !run.connectionLost && (
        <p className="text-sm text-muted-foreground">
          {run.status === "queued" ? "Waiting for a worker…" : "Working on it…"}
        </p>
      )}
      {run.connectionLost && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-warning">
          The live connection was lost. The answer continues without it.
          <Button variant="outline" size="sm" onClick={() => void reload()}>
            Load it again
          </Button>
        </div>
      )}
      <Proposals ids={proposals} />
    </>
  );
}

/** One question and its answer. */
export function Turn({
  turn,
  names,
  latest,
}: {
  turn: AssistantTurn;
  names: Names;
  latest: boolean;
}) {
  const element = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (latest) element.current?.scrollIntoView({ block: "nearest" });
  }, [latest]);
  return (
    <li ref={element} className="space-y-3">
      <p className="ml-auto w-fit max-w-[85%] rounded-lg bg-secondary px-3.5 py-2 text-sm break-words whitespace-pre-wrap">
        <span className="sr-only">You asked: </span>
        {turn.question}
      </p>
      {isFinished(turn) ? (
        <FinishedTurn turn={turn} names={names} />
      ) : (
        <LiveAnswer turn={turn} names={names} />
      )}
    </li>
  );
}
