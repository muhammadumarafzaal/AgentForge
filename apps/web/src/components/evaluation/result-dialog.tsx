"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { RatingForm } from "@/components/evaluation/rating-form";
import { ResultStatusLabel } from "@/components/evaluation/statuses";
import { MockBadge } from "@/components/run-status";
import { ErrorState, ListSkeleton } from "@/components/states";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  formatValue,
  metricName,
  useResult,
  type Metric,
  type ResultDetail,
  type Score,
} from "@/lib/evaluation";
import { formatCost, formatDuration, formatNumber } from "@/lib/format";
import { useSession } from "@/lib/session";

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="min-w-0">
      <h3 className="mb-1.5 text-sm font-medium">{title}</h3>
      {children}
    </section>
  );
}

export function Text({ children }: { children: string }) {
  return (
    <p className="max-h-72 overflow-y-auto rounded-lg border bg-card p-3 text-sm leading-relaxed break-words whitespace-pre-wrap">
      {children}
    </p>
  );
}

function ScoreValue({ score, metric }: { score: Score; metric: Metric }) {
  if (score.status === "failed") return <span className="text-destructive">Evaluator failed</span>;
  if (score.status === "not_applicable")
    return <span className="text-muted-foreground">Not applicable</span>;
  return <span className="font-medium tabular-nums">{formatValue(metric.unit, score.value)}</span>;
}

function Detail({ result, metrics }: { result: ResultDetail; metrics: Metric[] }) {
  const { can } = useSession();
  const names = new Map(metrics.map((metric) => [metric.key, metric]));
  const { example } = result;
  const own = result.human_ratings.find((rating) => rating.own);
  return (
    <div className="min-w-0 space-y-5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
        <ResultStatusLabel status={result.status} />
        {result.is_mock && <MockBadge />}
        <span>{formatDuration(result.latency_ms)}</span>
        {result.tokens !== null && result.tokens !== undefined && (
          <span>{formatNumber(result.tokens)} tokens</span>
        )}
        {result.latency_ms !== null && <span>Run: {formatCost(result.cost_usd)}</span>}
        {result.scores.some((score) => score.provider_kind) && (
          <span>Evaluation: {formatCost(result.evaluation_cost_usd)}</span>
        )}
        {result.run_id && (
          <Link href={`/runs/${result.run_id}`} className="underline underline-offset-4">
            Open the run
          </Link>
        )}
        {result.trace_id && (
          <Link
            href={`/observability/traces/${result.trace_id}`}
            className="underline underline-offset-4"
          >
            Open the trace
          </Link>
        )}
      </div>
      {result.error_message && (
        <p role="alert" className="rounded-lg border border-destructive/40 p-3 text-sm text-destructive">
          {result.error_message}
        </p>
      )}
      <Block title="Input">
        <Text>{example.input}</Text>
      </Block>
      <div className="grid gap-5 sm:grid-cols-2">
        <Block title="Expected answer">
          {example.expected_output ? (
            <Text>{example.expected_output}</Text>
          ) : (
            <p className="text-sm text-muted-foreground">None given.</p>
          )}
        </Block>
        <Block title="Answer">
          {result.output_hidden ? (
            <p className="text-sm text-muted-foreground">
              Hidden. The run used documents or personal memory that you may not read.
            </p>
          ) : result.output ? (
            <Text>{result.output}</Text>
          ) : (
            <p className="text-sm text-muted-foreground">There is no answer.</p>
          )}
        </Block>
      </div>
      {result.scores.length > 0 && (
        <Block title="Scores">
          <ul className="divide-y rounded-lg border">
            {result.scores.map((score) => {
              const metric = names.get(score.metric);
              if (!metric) return null;
              return (
                <li key={score.metric} className="space-y-1 px-3 py-2 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="min-w-0 break-words">{metricName(metric)}</span>
                    <span className="flex items-center gap-2">
                      {score.is_mock && <MockBadge />}
                      <ScoreValue score={score} metric={metric} />
                    </span>
                  </div>
                  {score.explanation && (
                    <p className="break-words whitespace-pre-wrap text-muted-foreground">
                      {score.explanation}
                    </p>
                  )}
                  {score.model && (
                    <p className="font-mono text-xs text-muted-foreground">
                      {score.model}
                      {score.prompt_version !== null && `, prompt ${score.prompt_version}`}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </Block>
      )}
      {result.human_ratings.length > 0 && (
        <Block title="Ratings by people">
          <ul className="space-y-2 text-sm">
            {result.human_ratings.map((rating) => (
              <li key={rating.id}>
                <span className="font-medium">{rating.rating} of 5</span>{" "}
                <span className="text-muted-foreground">
                  by {rating.own ? "you" : (rating.rater_name ?? "a deleted user")}
                </span>
                {rating.comment && <p className="break-words">{rating.comment}</p>}
              </li>
            ))}
          </ul>
        </Block>
      )}
      {can("evaluations:write") && result.status === "succeeded" && !result.output_hidden && (
        <RatingForm key={own?.updated_at} resultId={result.id} own={own} />
      )}
    </div>
  );
}

export function ResultDialog({
  resultId,
  metrics,
  onClose,
}: {
  resultId: string;
  metrics: Metric[];
  onClose: () => void;
}) {
  const result = useResult(resultId);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>
            {result.data ? `Example ${result.data.example.position}` : "Example"}
          </DialogTitle>
          <DialogDescription>
            {result.data && `Answered by ${result.data.agent_name} v${result.data.version}`}
          </DialogDescription>
        </DialogHeader>
        {result.error ? (
          <ErrorState error={result.error} onRetry={() => void result.refetch()} />
        ) : !result.data ? (
          <ListSkeleton />
        ) : (
          <Detail result={result.data} metrics={metrics} />
        )}
      </DialogContent>
    </Dialog>
  );
}
