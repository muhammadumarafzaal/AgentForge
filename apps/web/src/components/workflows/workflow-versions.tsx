"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import { StaticCanvas } from "@/components/workflows/canvas";
import { Outline } from "@/components/workflows/outline";
import { api, type Page, type WorkflowDefinition, type WorkflowVersion } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { cn } from "cn";

export function WorkflowVersions({
  workflowId,
  onEdit,
}: {
  workflowId: string;
  /** Loads a version into the editor. Left out when the reader cannot edit. */
  onEdit?: (definition: WorkflowDefinition) => void;
}) {
  const versions = useQuery({
    queryKey: ["workflows", workflowId, "versions"],
    queryFn: () => api.get<Page<WorkflowVersion>>(`/workflows/${workflowId}/versions?limit=100`),
  });
  const [selected, setSelected] = useState<string | null>(null);
  if (versions.error)
    return <ErrorState error={versions.error} onRetry={() => void versions.refetch()} />;
  if (!versions.data) return <ListSkeleton />;
  const items = versions.data.items;
  const shown = items.find((version) => version.id === selected) ?? items[0];
  return (
    <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
      <ol className="max-h-[32rem] divide-y self-start overflow-y-auto rounded-lg border">
        {items.map((version, index) => (
          <li key={version.id}>
            <button
              type="button"
              aria-pressed={version === shown}
              onClick={() => setSelected(version.id)}
              className={cn(
                "w-full px-4 py-3 text-left text-sm outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
                version === shown && "bg-accent",
              )}
            >
              <span className="font-medium">Version {version.number}</span>
              {index === 0 && <span className="ml-2 text-xs text-muted-foreground">Latest</span>}
              {version.note && (
                <span className="block break-words text-muted-foreground">{version.note}</span>
              )}
              <span className="block text-xs text-muted-foreground">
                {formatDate(version.created_at)}
              </span>
            </button>
          </li>
        ))}
      </ol>
      <section aria-label={`Version ${shown.number}`} className="min-w-0">
        <div className="mb-3 flex min-h-8 items-center justify-between gap-3">
          <h2 className="font-medium">Version {shown.number}</h2>
          {onEdit && (
            <Button
              variant="outline"
              size="sm"
              className="hidden lg:inline-flex"
              onClick={() => onEdit(shown.definition)}
            >
              Load into the editor
            </Button>
          )}
        </div>
        <div className="hidden h-[32rem] overflow-hidden rounded-lg border lg:block">
          <StaticCanvas key={shown.id} definition={shown.definition} />
        </div>
        <div className="lg:hidden">
          <Outline definition={shown.definition} />
        </div>
      </section>
    </div>
  );
}
