"use client";

import { Database, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { DatasetDialog } from "@/components/evaluation/dataset-dialog";
import { ArchiveFilter, ProjectFilter } from "@/components/evaluation/project-filter";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import { useDatasets } from "@/lib/evaluation";
import { formatNumber, formatRelative } from "@/lib/format";
import { useProjects } from "@/lib/queries";
import { useSession } from "@/lib/session";

export function DatasetList() {
  const router = useRouter();
  const { can } = useSession();
  const [project, setProject] = useState<string>();
  const [archived, setArchived] = useState(false);
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const names = new Map(useProjects().data?.items.map((p) => [p.id, p.name]));
  const datasets = useDatasets(
    new URLSearchParams({
      limit: String(PAGE_SIZE),
      offset: String(offset),
      archived: String(archived),
      ...(project && { project_id: project }),
    }).toString(),
  );
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-2">
          <ProjectFilter
            value={project}
            onChange={(next) => {
              setProject(next);
              setOffset(0);
            }}
          />
          <ArchiveFilter
            archived={archived}
            onChange={(next) => {
              setArchived(next);
              setOffset(0);
            }}
          />
        </div>
        {can("evaluations:write") && (
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> Create dataset
          </Button>
        )}
      </div>
      {datasets.error ? (
        <ErrorState error={datasets.error} onRetry={() => void datasets.refetch()} />
      ) : !datasets.data ? (
        <ListSkeleton />
      ) : datasets.data.items.length === 0 ? (
        <EmptyState icon={Database} title={archived ? "No archived datasets" : "No datasets yet"}>
          A dataset holds questions, and what a good agent answers or does.
        </EmptyState>
      ) : (
        <ul className="divide-y rounded-lg border">
          {datasets.data.items.map((dataset) => (
            <li key={dataset.id}>
              <Link
                href={`/evaluation/datasets/${dataset.id}`}
                className="flex items-center gap-4 px-4 py-3 outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
              >
                <span className="min-w-0 flex-1">
                  <span className="font-medium">{dataset.name}</span>
                  {dataset.description && (
                    <span className="block truncate text-sm text-muted-foreground">
                      {dataset.description}
                    </span>
                  )}
                </span>
                <span className="hidden text-sm text-muted-foreground sm:block">
                  {names.get(dataset.project_id)}
                </span>
                <span className="text-right text-sm whitespace-nowrap text-muted-foreground tabular-nums">
                  {formatNumber(dataset.latest_version.example_count)}{" "}
                  {dataset.latest_version.example_count === 1 ? "example" : "examples"}
                  <span className="block text-xs">{formatRelative(dataset.updated_at)}</span>
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      <Pagination offset={offset} total={datasets.data?.total ?? 0} onChange={setOffset} />
      {creating && (
        <DatasetDialog
          projectId={project}
          onClose={() => setCreating(false)}
          onSaved={(dataset) => router.push(`/evaluation/datasets/${dataset.id}`)}
        />
      )}
    </>
  );
}
