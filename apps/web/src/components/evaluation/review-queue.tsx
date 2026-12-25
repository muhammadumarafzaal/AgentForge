"use client";

import { CircleCheck } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { RatingForm } from "@/components/evaluation/rating-form";
import { Text } from "@/components/evaluation/result-dialog";
import { MockBadge } from "@/components/run-status";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import { useReviews } from "@/lib/evaluation";

/** One answer at a time. What a judge thought stays out, so that it influences nobody. */
export function ReviewQueue({ experimentId }: { experimentId: string | null }) {
  const [skipped, setSkipped] = useState(0);
  const reviews = useReviews(
    `limit=1&offset=${skipped}${experimentId ? `&experiment_id=${experimentId}` : ""}`,
  );
  if (reviews.error)
    return <ErrorState error={reviews.error} onRetry={() => void reviews.refetch()} />;
  if (!reviews.data) return <ListSkeleton />;
  const [item] = reviews.data.items;
  const filter = experimentId && (
    <Link
      href="/evaluation?tab=review"
      replace
      className="text-sm underline underline-offset-4"
    >
      Show the answers of all experiments
    </Link>
  );
  if (!item)
    return (
      <EmptyState
        icon={CircleCheck}
        title={skipped > 0 ? "That was the last answer" : "No answers to rate"}
        action={
          skipped > 0 ? (
            <Button variant="outline" onClick={() => setSkipped(0)}>
              Go back to the {skipped === 1 ? "skipped answer" : `${skipped} skipped answers`}
            </Button>
          ) : (
            filter
          )
        }
      >
        {skipped === 0 && "Answers of experiments appear here until you have rated them."}
      </EmptyState>
    );
  return (
    <section aria-label="Answer to rate" className="max-w-3xl space-y-5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
        <span className="tabular-nums">
          {reviews.data.total} {reviews.data.total === 1 ? "answer" : "answers"} to rate
        </span>
        <Link
          href={`/evaluation/experiments/${item.experiment_id}`}
          className="underline-offset-4 hover:underline"
        >
          {item.experiment_name}
        </Link>
        <span>
          {item.agent_name} v{item.version}
        </span>
        {item.is_mock && <MockBadge />}
        {filter}
      </div>
      <div>
        <h2 className="mb-1.5 text-sm font-medium">Input</h2>
        <Text>{item.input}</Text>
      </div>
      <div className="grid gap-5 sm:grid-cols-2">
        <div className="min-w-0">
          <h2 className="mb-1.5 text-sm font-medium">Answer</h2>
          <Text>{item.output}</Text>
        </div>
        {item.expected_output && (
          <div className="min-w-0">
            <h2 className="mb-1.5 text-sm font-medium">Expected answer</h2>
            <Text>{item.expected_output}</Text>
          </div>
        )}
      </div>
      <RatingForm key={item.result_id} resultId={item.result_id}>
        <Button
          type="button"
          variant="ghost"
          disabled={reviews.isFetching}
          onClick={() => setSkipped(skipped + 1)}
        >
          Skip
        </Button>
      </RatingForm>
    </section>
  );
}
