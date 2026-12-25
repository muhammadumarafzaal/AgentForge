"use client";

import { ArrowLeftRight } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { ChangesChart } from "@/components/evaluation/changes-chart";
import { MockNotice, VerdictLabel } from "@/components/evaluation/statuses";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { buttonVariants } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  exampleChanges,
  formatDifference,
  formatValue,
  metricName,
  useComparison,
  variantName,
  type ComparedMetric,
  type Comparison,
} from "@/lib/evaluation";
import { cn } from "cn";

function Side({ label, side }: { label: string; side: Comparison["baseline"] }) {
  return (
    <div className="min-w-0 bg-card px-4 py-3">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-sm">
        <span className="font-medium">{variantName(side)}</span>
        <Link
          href={`/evaluation/experiments/${side.experiment_id}`}
          className="block truncate text-muted-foreground hover:underline"
        >
          {side.experiment_name}
        </Link>
        {side.unanswered > 0 && (
          <span className="text-warning">
            {side.unanswered} {side.unanswered === 1 ? "example has" : "examples have"} no answer
          </span>
        )}
      </dd>
    </div>
  );
}

function MetricTable({ comparison }: { comparison: Comparison }) {
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Metric</TableHead>
            <TableHead>Verdict</TableHead>
            <TableHead className="text-right">Baseline</TableHead>
            <TableHead className="text-right">Candidate</TableHead>
            <TableHead className="text-right">Difference</TableHead>
            <TableHead className="text-right">Examples</TableHead>
            <TableHead className="text-right">Better</TableHead>
            <TableHead className="text-right">Worse</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {comparison.metrics.map((metric) => (
            <TableRow key={metric.key}>
              <TableHead scope="row" className="max-w-56 truncate font-normal">
                {metricName(metric)}
              </TableHead>
              <TableCell>
                <VerdictLabel verdict={metric.verdict} />
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatValue(metric.unit, metric.baseline_mean)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatValue(metric.unit, metric.candidate_mean)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatDifference(metric.unit, metric.difference)}
                {metric.interval && (
                  <span className="block text-xs text-muted-foreground">
                    {formatDifference(metric.unit, metric.interval[0])} to{" "}
                    {formatDifference(metric.unit, metric.interval[1])}
                  </span>
                )}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {metric.pairs} of {comparison.total}
              </TableCell>
              <TableCell className="text-right tabular-nums">{metric.improved}</TableCell>
              <TableCell className="text-right tabular-nums">{metric.regressed}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

const FILTERS = [
  { value: "worse", label: "Worse" },
  { value: "better", label: "Better" },
  { value: "all", label: "All" },
] as const;
type Filter = (typeof FILTERS)[number]["value"];

function Examples({ comparison }: { comparison: Comparison }) {
  const first =
    comparison.metrics.find((metric) => metric.evaluator_version_id) ?? comparison.metrics[0];
  const [key, setKey] = useState(first.key);
  const [filter, setFilter] = useState<Filter>("all");
  const [offset, setOffset] = useState(0);
  const metric: ComparedMetric = comparison.metrics.find((m) => m.key === key) ?? first;
  const rows = exampleChanges(comparison.examples, metric).filter(
    ({ gain }) =>
      filter === "all" || (gain !== null && (filter === "worse" ? gain < 0 : gain > 0)),
  );
  return (
    <>
      <div className="mb-3 flex flex-wrap gap-2">
        <Picker
          aria-label="Metric of the examples"
          className="w-56"
          value={metric.key}
          onChange={(next) => {
            setKey(next);
            setOffset(0);
          }}
          options={comparison.metrics.map((m) => ({ value: m.key, label: metricName(m) }))}
        />
        <Picker
          aria-label="Change"
          className="w-32"
          value={filter}
          onChange={(next) => {
            setFilter(next as Filter);
            setOffset(0);
          }}
          options={[...FILTERS]}
        />
      </div>
      {rows.length === 0 ? (
        <p className="rounded-lg border border-dashed px-6 py-12 text-center text-sm text-muted-foreground">
          No example matches this filter.
        </p>
      ) : (
        <div className="rounded-lg border">
          <Table aria-label="Examples">
            <TableHeader>
              <TableRow>
                <TableHead className="w-10 text-right">#</TableHead>
                <TableHead>Input</TableHead>
                <TableHead className="text-right">Baseline</TableHead>
                <TableHead className="text-right">Candidate</TableHead>
                <TableHead className="text-right">Difference</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.slice(offset, offset + PAGE_SIZE).map((row) => (
                <TableRow key={row.id}>
                  <TableCell className="text-right text-muted-foreground tabular-nums">
                    {row.position}
                  </TableCell>
                  <TableCell className="max-w-80 truncate">{row.input}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatValue(metric.unit, row.baseline)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatValue(metric.unit, row.candidate)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatDifference(metric.unit, row.difference)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <Pagination offset={offset} total={rows.length} onChange={setOffset} />
    </>
  );
}

function ComparisonView({ baseline, candidate }: { baseline: string; candidate: string }) {
  const query = useComparison(baseline, candidate);
  if (query.error)
    return (
      <ErrorState
        title="These results cannot be compared"
        error={query.error}
        onRetry={() => void query.refetch()}
      />
    );
  if (!query.data) return <ListSkeleton />;
  const comparison = query.data;
  return (
    <>
      <Link
        href="/evaluation"
        className="mb-2 inline-block text-sm text-muted-foreground underline-offset-4 hover:underline"
      >
        Experiments
      </Link>
      <PageHeader
        title="Comparison"
        description={
          <Link
            href={`/evaluation/datasets/${comparison.dataset_id}`}
            className="hover:underline"
          >
            {comparison.dataset_name} v{comparison.dataset_version}
          </Link>
        }
        actions={
          <Link
            href={`/evaluation/compare?baseline=${candidate}&candidate=${baseline}`}
            replace
            className={cn(buttonVariants({ variant: "outline" }))}
          >
            <ArrowLeftRight aria-hidden /> Swap
          </Link>
        }
      />
      <div className="space-y-8">
        {comparison.metrics.some((metric) => metric.is_mock) && <MockNotice />}
        <dl className="grid gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-2">
          <Side label="Baseline" side={comparison.baseline} />
          <Side label="Candidate" side={comparison.candidate} />
        </dl>
        <section>
          <h2 className="mb-1 font-medium">Metrics</h2>
          <p className="mb-3 max-w-3xl text-sm text-muted-foreground">
            Only examples with a value on both sides are compared. The range below a difference is
            its 95% confidence interval. When it includes zero, the difference may be chance.
          </p>
          <MetricTable comparison={comparison} />
          {comparison.not_compared.length > 0 && (
            <p className="mt-3 text-sm text-muted-foreground">
              Not compared, because only one side used it or the settings differ:{" "}
              {comparison.not_compared.join(", ")}.
            </p>
          )}
        </section>
        <ChangesChart metrics={comparison.metrics} />
        <section>
          <h2 className="mb-3 font-medium">Examples</h2>
          <Examples comparison={comparison} />
        </section>
      </div>
    </>
  );
}

function Selection() {
  const params = useSearchParams();
  const baseline = params.get("baseline");
  const candidate = params.get("candidate");
  if (baseline && candidate) return <ComparisonView baseline={baseline} candidate={candidate} />;
  return (
    <>
      <PageHeader title="Comparison" />
      <EmptyState
        icon={ArrowLeftRight}
        title="Nothing to compare yet"
        action={
          <Link href="/evaluation" className={cn(buttonVariants({ variant: "outline" }))}>
            Go to experiments
          </Link>
        }
      >
        Open an experiment and choose Compare to see two versions of an agent side by side.
      </EmptyState>
    </>
  );
}

export default function ComparePage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <Selection />
    </Suspense>
  );
}
