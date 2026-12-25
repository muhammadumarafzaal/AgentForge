"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Ruler } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ConfirmButton } from "@/components/confirm-button";
import { EvaluatorDialog } from "@/components/evaluation/evaluator-dialog";
import { ArchiveFilter, ProjectFilter } from "@/components/evaluation/project-filter";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api";
import { useEvaluators, type Evaluator } from "@/lib/evaluation";
import { typeLabel } from "@/lib/evaluator-form";
import { useProjects } from "@/lib/queries";
import { useSession } from "@/lib/session";

export function EvaluatorList() {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const [project, setProject] = useState<string>();
  const [archived, setArchived] = useState(false);
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<Evaluator | "new" | null>(null);
  const names = new Map(useProjects().data?.items.map((p) => [p.id, p.name]));
  const evaluators = useEvaluators(
    new URLSearchParams({
      limit: String(PAGE_SIZE),
      offset: String(offset),
      archived: String(archived),
      ...(project && { project_id: project }),
    }).toString(),
  );
  const archive = useMutation({
    mutationFn: ({ id, on }: { id: string; on: boolean }) =>
      api.patch(`/evaluators/${id}`, { archived: on }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["evaluators"] }),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const writable = can("evaluations:write");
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
        {writable && (
          <Button onClick={() => setEditing("new")}>
            <Plus aria-hidden /> Create evaluator
          </Button>
        )}
      </div>
      {evaluators.error ? (
        <ErrorState error={evaluators.error} onRetry={() => void evaluators.refetch()} />
      ) : !evaluators.data ? (
        <ListSkeleton />
      ) : evaluators.data.items.length === 0 ? (
        <EmptyState icon={Ruler} title={archived ? "No archived evaluators" : "No evaluators yet"}>
          An evaluator measures one thing about each answer. Latency, tokens and cost are always
          measured.
        </EmptyState>
      ) : (
        <ul aria-label="Evaluators" className="divide-y rounded-lg border">
          {evaluators.data.items.map((evaluator) => (
            <li key={evaluator.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
              <div className="min-w-48 flex-1">
                <p className="font-medium">
                  {evaluator.name}{" "}
                  <span className="font-mono text-xs font-normal text-muted-foreground">
                    v{evaluator.latest_version.number}
                  </span>
                </p>
                <p className="text-sm text-muted-foreground">
                  {evaluator.description || typeLabel(evaluator.latest_version.config.type)}
                </p>
              </div>
              <span className="hidden text-sm text-muted-foreground sm:block">
                {names.get(evaluator.project_id)}
              </span>
              {writable &&
                (archived ? (
                  <Button
                    variant="outline"
                    size="sm"
                    aria-label={`Restore ${evaluator.name}`}
                    onClick={() => archive.mutate({ id: evaluator.id, on: false })}
                  >
                    Restore
                  </Button>
                ) : (
                  <span className="flex gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      aria-label={`Edit ${evaluator.name}`}
                      onClick={() => setEditing(evaluator)}
                    >
                      Edit
                    </Button>
                    <ConfirmButton
                      label="Archive"
                      aria-label={`Archive ${evaluator.name}`}
                      title={`Archive ${evaluator.name}?`}
                      description="It can no longer be used for new experiments. Earlier results stay, and you can restore it."
                      onConfirm={() => archive.mutate({ id: evaluator.id, on: true })}
                    />
                  </span>
                ))}
            </li>
          ))}
        </ul>
      )}
      <Pagination offset={offset} total={evaluators.data?.total ?? 0} onChange={setOffset} />
      {editing && (
        <EvaluatorDialog
          evaluator={editing === "new" ? undefined : editing}
          projectId={project}
          onClose={() => setEditing(null)}
        />
      )}
    </>
  );
}
