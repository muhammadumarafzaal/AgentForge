"use client";

import { useState } from "react";

import { ResultDialog } from "@/components/evaluation/result-dialog";
import { ResultStatusLabel } from "@/components/evaluation/statuses";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { ErrorState, ListSkeleton } from "@/components/states";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  formatValue,
  useResults,
  variantName,
  type Experiment,
  type Metric,
  type Result,
} from "@/lib/evaluation";
import { cn } from "cn";

const FILTERS = [
  { value: "all", label: "All examples" },
  { value: "failed", label: "Failed runs" },
  { value: "needs_approval", label: "Needed an approval" },
  { value: "unscored", label: "Failed evaluators" },
];

function Cell({
  result,
  metrics,
  label,
  onOpen,
}: {
  result: Result;
  metrics: Metric[];
  label: string;
  onOpen: () => void;
}) {
  const scores = new Map(result.scores.map((score) => [score.metric, score]));
  return (
    <button
      type="button"
      onClick={onOpen}
      className="block w-64 space-y-1 rounded-sm p-1 text-left outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring"
    >
      <span className="sr-only">{label}: </span>
      {result.status !== "succeeded" && <ResultStatusLabel status={result.status} />}
      <span
        className={cn(
          "line-clamp-2 text-sm break-words whitespace-normal",
          (result.output_hidden || !result.output_preview) && "text-muted-foreground",
        )}
      >
        {result.output_hidden
          ? "Hidden answer"
          : (result.output_preview ?? result.error_message ?? "")}
      </span>
      {result.scores.length > 0 && (
        <span className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
          {metrics.map((metric) => {
            const score = scores.get(metric.key);
            if (!score || score.status === "not_applicable") return null;
            return (
              <span key={metric.key} className="whitespace-nowrap">
                {metric.label}{" "}
                {score.status === "failed" ? (
                  <span className="text-destructive">failed</span>
                ) : (
                  <span className="font-medium text-foreground tabular-nums">
                    {formatValue(metric.unit, score.value)}
                  </span>
                )}
              </span>
            );
          })}
        </span>
      )}
    </button>
  );
}

/** One row per example, one column per agent version. */
export function ResultMatrix({ experiment }: { experiment: Experiment }) {
  const [show, setShow] = useState("all");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  const results = useResults(
    experiment.id,
    new URLSearchParams({
      limit: String(PAGE_SIZE),
      offset: String(offset),
      ...(show !== "all" && { show }),
    }).toString(),
  );
  const measured = experiment.metrics.filter((metric) => metric.evaluator_version_id);
  return (
    <>
      <Picker
        aria-label="Show"
        className="mb-4 w-52"
        value={show}
        onChange={(next) => {
          setShow(next);
          setOffset(0);
        }}
        options={FILTERS}
      />
      {results.error ? (
        <ErrorState error={results.error} onRetry={() => void results.refetch()} />
      ) : !results.data ? (
        <ListSkeleton />
      ) : results.data.items.length === 0 ? (
        <p className="rounded-lg border border-dashed px-6 py-12 text-center text-sm text-muted-foreground">
          No example matches this filter.
        </p>
      ) : (
        <div className="rounded-lg border">
          <Table aria-label="Results">
            <TableHeader>
              <TableRow>
                <TableHead className="w-10 text-right">#</TableHead>
                <TableHead>Input</TableHead>
                {experiment.variants.map((variant) => (
                  <TableHead key={variant.id}>{variantName(variant)}</TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {results.data.items.map(({ example, results: cells }) => (
                <TableRow key={example.id} className="hover:bg-transparent">
                  <TableCell className="text-right align-top text-muted-foreground tabular-nums">
                    {example.position}
                  </TableCell>
                  <TableCell className="align-top">
                    <span className="line-clamp-3 w-40 break-words whitespace-normal sm:w-56">
                      {example.input}
                    </span>
                  </TableCell>
                  {cells.map((result, index) => (
                    <TableCell key={result.id} className="p-1 align-top">
                      <Cell
                        result={result}
                        metrics={measured}
                        label={`Open the result of ${variantName(experiment.variants[index])} for example ${example.position}`}
                        onOpen={() => setOpen(result.id)}
                      />
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <Pagination offset={offset} total={results.data?.total ?? 0} onChange={setOffset} />
      {open && (
        <ResultDialog resultId={open} metrics={experiment.metrics} onClose={() => setOpen(null)} />
      )}
    </>
  );
}
