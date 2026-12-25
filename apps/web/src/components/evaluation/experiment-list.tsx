"use client";

import { FlaskConical, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { CreateExperiment } from "@/components/evaluation/create-experiment";
import { ProjectFilter } from "@/components/evaluation/project-filter";
import { ExperimentStatusLabel, GateLabel } from "@/components/evaluation/statuses";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { MockBadge } from "@/components/run-status";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { countResults, useExperiments, variantName } from "@/lib/evaluation";
import { formatDate, formatRelative } from "@/lib/format";
import { useSession } from "@/lib/session";

export function ExperimentList() {
  const { can } = useSession();
  const [project, setProject] = useState<string>();
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const experiments = useExperiments(
    new URLSearchParams({
      limit: String(PAGE_SIZE),
      offset: String(offset),
      ...(project && { project_id: project }),
    }).toString(),
  );
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <ProjectFilter
          value={project}
          onChange={(next) => {
            setProject(next);
            setOffset(0);
          }}
        />
        {can("evaluations:write") && (
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> Start experiment
          </Button>
        )}
      </div>
      {experiments.error ? (
        <ErrorState error={experiments.error} onRetry={() => void experiments.refetch()} />
      ) : !experiments.data ? (
        <ListSkeleton />
      ) : experiments.data.items.length === 0 ? (
        <EmptyState icon={FlaskConical} title="No experiments yet">
          An experiment runs every example of a dataset with one or more agent versions, and measures
          the answers.
        </EmptyState>
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Experiment</TableHead>
                <TableHead>Agents</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Finished</TableHead>
                <TableHead>Limits</TableHead>
                <TableHead className="text-right">Started</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {experiments.data.items.map((experiment) => {
                const { finished, failed } = countResults(experiment);
                return (
                  <TableRow key={experiment.id} className="relative">
                    <TableCell className="max-w-64">
                      <Link
                        href={`/evaluation/experiments/${experiment.id}`}
                        className="block truncate font-medium outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring focus-visible:after:ring-inset"
                      >
                        {experiment.name}
                      </Link>
                      <span className="block truncate text-muted-foreground">
                        {experiment.dataset_name} v{experiment.dataset_version}
                      </span>
                    </TableCell>
                    <TableCell className="max-w-56 truncate text-muted-foreground">
                      {experiment.variants.map(variantName).join(", ")}
                    </TableCell>
                    <TableCell>
                      <span className="flex items-center gap-2">
                        <ExperimentStatusLabel experiment={experiment} />
                        {experiment.is_mock && <MockBadge />}
                      </span>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {finished} of {experiment.total}
                      {failed > 0 && <span className="block text-destructive">{failed} failed</span>}
                    </TableCell>
                    <TableCell>
                      {experiment.passed === null ? "–" : <GateLabel passed={experiment.passed} />}
                    </TableCell>
                    <TableCell
                      className="text-right whitespace-nowrap text-muted-foreground"
                      title={formatDate(experiment.created_at)}
                    >
                      {formatRelative(experiment.created_at)}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      <Pagination offset={offset} total={experiments.data?.total ?? 0} onChange={setOffset} />
      {creating && <CreateExperiment onClose={() => setCreating(false)} />}
    </>
  );
}
