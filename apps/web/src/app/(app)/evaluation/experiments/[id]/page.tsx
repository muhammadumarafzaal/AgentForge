"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import type { ReactNode } from "react";
import { toast } from "sonner";

import { AverageChart, AverageTable } from "@/components/evaluation/averages";
import { CompareForm } from "@/components/evaluation/compare-form";
import { ExportMenu } from "@/components/evaluation/export-menu";
import { ResultMatrix } from "@/components/evaluation/result-matrix";
import { ExperimentStatusLabel, GateLabel, MockNotice } from "@/components/evaluation/statuses";
import { MockBadge } from "@/components/run-status";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api";
import {
  countResults,
  formatValue,
  isActive,
  metricName,
  useExperiment,
  variantName,
  type Experiment,
} from "@/lib/evaluation";
import { formatCost, formatShortDate } from "@/lib/format";
import { useSession } from "@/lib/session";

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h2 className="mb-3 font-medium">{title}</h2>
      {children}
    </section>
  );
}

function Actions({ experiment }: { experiment: Experiment }) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const reload = () => queryClient.invalidateQueries({ queryKey: ["experiments"] });
  const options = {
    onSuccess: reload,
    onError: (error: Error) => toast.error(errorMessage(error)),
  };
  const url = `/experiments/${experiment.id}`;
  const cancel = useMutation({ mutationFn: () => api.post(`${url}/cancel`), ...options });
  const resume = useMutation({
    mutationFn: (retry_failed: boolean) => api.post(`${url}/resume`, { retry_failed }),
    ...options,
  });
  const active = isActive(experiment.status);
  const { failed, needsApproval, left } = countResults(experiment);
  // Coverage tells whether an evaluator failed for an answer that exists.
  const unscored = experiment.averages.some(
    (a) =>
      !a.metric.startsWith("run:") &&
      a.missing > 0 &&
      a.missing > failed + needsApproval + left,
  );
  const mayResume = can("evaluations:write") && experiment.own && (!active || experiment.stalled);
  return (
    <>
      {active && can("evaluations:write") && (
        <Button variant="outline" disabled={cancel.isPending} onClick={() => cancel.mutate()}>
          Stop experiment
        </Button>
      )}
      {mayResume && left > 0 && (
        <Button disabled={resume.isPending} onClick={() => resume.mutate(false)}>
          Resume
        </Button>
      )}
      {mayResume && left === 0 && (failed > 0 || needsApproval > 0 || unscored) && (
        <Button variant="outline" disabled={resume.isPending} onClick={() => resume.mutate(true)}>
          Repeat what failed
        </Button>
      )}
      <ExportMenu path={`${url}/export`} fileName={experiment.name} />
    </>
  );
}

function Progress({ experiment }: { experiment: Experiment }) {
  const { finished, failed, needsApproval } = countResults(experiment);
  const parts = [
    `${finished} of ${experiment.total} finished`,
    failed > 0 && `${failed} failed`,
    needsApproval > 0 && `${needsApproval} needed an approval`,
  ].filter(Boolean);
  return (
    <div className="space-y-2">
      <div
        role="progressbar"
        aria-label="Progress"
        aria-valuemin={0}
        aria-valuemax={experiment.total}
        aria-valuenow={finished}
        className="h-1.5 overflow-hidden rounded-full bg-secondary"
      >
        <div
          className="h-full rounded-full bg-primary transition-[width]"
          style={{ width: `${(finished / experiment.total) * 100}%` }}
        />
      </div>
      <p className="text-sm text-muted-foreground tabular-nums">{parts.join(", ")}</p>
    </div>
  );
}

function Limits({ experiment }: { experiment: Experiment }) {
  const metrics = new Map(experiment.metrics.map((metric) => [metric.key, metric]));
  const variants = new Map(experiment.variants.map((variant) => [variant.id, variant]));
  return (
    <ul className="divide-y rounded-lg border">
      {experiment.gate.map((check, index) => {
        const metric = metrics.get(check.metric)!;
        const { min, max } = check.threshold;
        const limits = [
          min !== null && min !== undefined && `at least ${formatValue(metric.unit, min)}`,
          max !== null && max !== undefined && `at most ${formatValue(metric.unit, max)}`,
        ].filter(Boolean);
        return (
          <li key={index} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2.5 text-sm">
            <GateLabel passed={check.met} />
            <span>
              {metricName(metric)} {limits.join(" and ")}
            </span>
            <span className="ml-auto text-muted-foreground">
              {variantName(variants.get(check.variant_id)!)}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

const percent = (share: number) => formatValue("score", share);

function JudgeAgreement({ experiment }: { experiment: Experiment }) {
  return (
    <ul className="space-y-2 text-sm">
      {experiment.agreement.map((agreement) => (
        <li key={agreement.evaluator_version_id} className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{agreement.evaluator_name}</span>
          {agreement.is_mock && <MockBadge />}
          <span className="text-muted-foreground">
            gave the same rating as people in {percent(agreement.exact)} of {agreement.ratings}{" "}
            {agreement.ratings === 1 ? "rating" : "ratings"}, and was at most one off in{" "}
            {percent(agreement.within_one)}.{" "}
            {agreement.bias !== 0 &&
              `On average it was ${Math.abs(agreement.bias).toFixed(1)} ${agreement.bias > 0 ? "more generous" : "stricter"}.`}
          </span>
        </li>
      ))}
    </ul>
  );
}

export default function ExperimentPage() {
  const { id } = useParams<{ id: string }>();
  const query = useExperiment(id);
  const { can } = useSession();
  if (query.error) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  if (!query.data) return <ListSkeleton />;
  const experiment = query.data;
  const active = isActive(experiment.status);
  const facts: [string, ReactNode][] = [
    ["Status", <ExperimentStatusLabel key="status" experiment={experiment} />],
    [
      "Dataset",
      <Link
        key="dataset"
        href={`/evaluation/datasets/${experiment.dataset_id}`}
        className="block truncate hover:underline"
      >
        {experiment.dataset_name} v{experiment.dataset_version}
      </Link>,
    ],
    ["Limits", experiment.passed === null ? "–" : <GateLabel passed={experiment.passed} />],
    ["Cost of the runs", formatCost(experiment.runs_cost_usd)],
    ["Cost of evaluation", formatCost(experiment.evaluation_cost_usd)],
    ["Started", formatShortDate(experiment.created_at)],
  ];
  return (
    <>
      <Link
        href="/evaluation"
        className="mb-2 inline-block text-sm text-muted-foreground underline-offset-4 hover:underline"
      >
        Experiments
      </Link>
      <PageHeader
        title={
          <span className="flex items-center gap-3">
            <span className="truncate">{experiment.name}</span>
            {experiment.is_mock && <MockBadge />}
          </span>
        }
        actions={<Actions experiment={experiment} />}
      />
      <div className="space-y-8">
        {experiment.is_mock && <MockNotice />}
        {experiment.status_message && (
          <p role="status" className="rounded-lg border border-warning/40 p-4 text-sm">
            {experiment.status_message}
            {experiment.status === "paused" && " Resume the experiment when the quota allows it."}
          </p>
        )}
        {experiment.stalled && (
          <p role="status" className="rounded-lg border border-warning/40 p-4 text-sm">
            The worker that executed this experiment has stopped.{" "}
            {experiment.own
              ? "Resume it to go on. Finished examples are kept."
              : "The person who started it can resume it."}
          </p>
        )}
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-3 lg:grid-cols-6">
          {facts.map(([label, value]) => (
            <div key={label} className="min-w-0 bg-card px-4 py-3">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="mt-1 text-sm">{value}</dd>
            </div>
          ))}
        </dl>
        <Progress experiment={experiment} />
        <Block title="Averages">
          <div className="space-y-4">
            <AverageTable experiment={experiment} />
            {experiment.variants.length > 1 && <AverageChart experiment={experiment} />}
          </div>
        </Block>
        {experiment.gate.length > 0 && (
          <Block title="Limits">
            <Limits experiment={experiment} />
          </Block>
        )}
        {!active && (
          <Block title="Compare">
            <CompareForm experiment={experiment} />
          </Block>
        )}
        {experiment.agreement.length > 0 && (
          <Block title="Agreement with people">
            <JudgeAgreement experiment={experiment} />
          </Block>
        )}
        <Block title="Results">
          {can("evaluations:write") && (experiment.results.succeeded ?? 0) > 0 && (
            <p className="mb-3 text-sm text-muted-foreground">
              <Link
                href={`/evaluation?tab=review&experiment=${experiment.id}`}
                className="underline underline-offset-4 hover:text-foreground"
              >
                Rate the answers
              </Link>{" "}
              one by one, without seeing what a judge said.
            </p>
          )}
          <ResultMatrix experiment={experiment} />
        </Block>
      </div>
    </>
  );
}
