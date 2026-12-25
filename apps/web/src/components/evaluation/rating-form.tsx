"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { FieldError } from "@/components/ui/field";
import { Textarea } from "@/components/ui/textarea";
import { api, errorMessage } from "@/lib/api";
import { cn } from "cn";

const SCALE = [
  { value: 1, label: "Unusable" },
  { value: 2, label: "Poor" },
  { value: 3, label: "Acceptable" },
  { value: 4, label: "Good" },
  { value: 5, label: "Excellent" },
];

export function RatingForm({
  resultId,
  own,
  onSaved,
  children,
}: {
  resultId: string;
  /** The rating this person gave before. */
  own?: { rating: number; comment: string };
  onSaved?: () => void;
  /** More buttons. */
  children?: ReactNode;
}) {
  const id = useId();
  const queryClient = useQueryClient();
  const [rating, setRating] = useState(own?.rating ?? null);
  const [comment, setComment] = useState(own?.comment ?? "");
  const save = useMutation({
    mutationFn: () => api.put(`/experiment-results/${resultId}/rating`, { rating, comment }),
    onSuccess: async () => {
      onSaved?.();
      await Promise.all(
        ["reviews", "experiment-results", "experiments"].map((key) =>
          queryClient.invalidateQueries({ queryKey: [key] }),
        ),
      );
    },
  });
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <fieldset>
        <legend className="mb-2 text-sm font-medium">Your rating</legend>
        <div className="flex flex-wrap gap-2">
          {SCALE.map(({ value, label }) => (
            <label
              key={value}
              className={cn(
                "flex cursor-pointer items-center gap-2 rounded-md border px-3 py-1.5 text-sm has-focus-visible:ring-2 has-focus-visible:ring-ring",
                rating === value ? "border-primary bg-primary/10" : "hover:bg-accent/60",
              )}
            >
              <input
                type="radio"
                name={id}
                className="sr-only"
                checked={rating === value}
                onChange={() => setRating(value)}
              />
              <span className="font-medium tabular-nums">{value}</span> {label}
            </label>
          ))}
        </div>
      </fieldset>
      <Textarea
        aria-label="Comment"
        placeholder="What is good or wrong about it? (optional)"
        maxLength={2000}
        value={comment}
        onChange={(event) => setComment(event.target.value)}
      />
      {save.error && <FieldError>{errorMessage(save.error)}</FieldError>}
      <div className="flex gap-2">
        <Button type="submit" disabled={rating === null || save.isPending}>
          {own ? "Change rating" : "Save rating"}
        </Button>
        {children}
      </div>
    </form>
  );
}
