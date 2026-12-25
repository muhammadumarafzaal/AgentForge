"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { ConfirmButton } from "@/components/confirm-button";
import { DatasetDialog } from "@/components/evaluation/dataset-dialog";
import { ExamplesEditor } from "@/components/evaluation/examples-editor";
import { ExportMenu } from "@/components/evaluation/export-menu";
import { Picker } from "@/components/picker";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api";
import { useDataset, useDatasetVersion, useDatasetVersions } from "@/lib/evaluation";
import { formatShortDate } from "@/lib/format";
import { useSession } from "@/lib/session";

export default function DatasetPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useSession();
  const queryClient = useQueryClient();
  // The latest version, unless another one was chosen or is being edited.
  const [chosen, setChosen] = useState<{ number: number; editing: boolean }>();
  const [renaming, setRenaming] = useState(false);
  // Changes with every saved or discarded draft, which starts the editor again.
  const [draft, setDraft] = useState(0);
  const query = useDataset(id);
  const versions = useDatasetVersions(id);
  const latest = query.data?.latest_version.number;
  const number = chosen?.number ?? latest;
  const version = useDatasetVersion(id, number);
  const archive = useMutation({
    mutationFn: (archived: boolean) => api.patch(`/datasets/${id}`, { archived }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["datasets"] }),
    onError: (error) => toast.error(errorMessage(error)),
  });
  if (query.error) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  if (!query.data) return <ListSkeleton />;
  const dataset = query.data;
  const archived = dataset.archived_at !== null;
  const writable = can("evaluations:write");
  return (
    <>
      <Link
        href="/evaluation?tab=datasets"
        className="mb-2 inline-block text-sm text-muted-foreground underline-offset-4 hover:underline"
      >
        Datasets
      </Link>
      <PageHeader
        title={dataset.name}
        description={archived ? "Archived. It can be read, but not changed." : dataset.description}
        actions={
          writable &&
          (archived ? (
            <Button variant="outline" onClick={() => archive.mutate(false)}>
              Restore
            </Button>
          ) : (
            <>
              <Button variant="outline" size="sm" onClick={() => setRenaming(true)}>
                Edit details
              </Button>
              <ConfirmButton
                label="Archive"
                title={`Archive ${dataset.name}?`}
                description="It can no longer be used for new experiments. Earlier results stay, and you can restore it."
                onConfirm={() => archive.mutate(true)}
              />
            </>
          ))
        }
      />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Picker
          aria-label="Version"
          className="w-72"
          value={number === undefined ? null : String(number)}
          disabled={chosen?.editing}
          onChange={(value) =>
            setChosen(
              Number(value) === latest ? undefined : { number: Number(value), editing: false },
            )
          }
          options={(versions.data?.items ?? [dataset.latest_version]).map((v) => ({
            value: String(v.number),
            label: `Version ${v.number}, ${formatShortDate(v.created_at)}${v.number === latest ? " (latest)" : ""}`,
          }))}
        />
        <ExportMenu
          path={`/datasets/${id}/versions/${number}/export`}
          fileName={`${dataset.name}-v${number}`}
        />
        {version.data?.note && (
          <p className="text-sm text-muted-foreground">{version.data.note}</p>
        )}
      </div>
      {version.error ? (
        <ErrorState error={version.error} onRetry={() => void version.refetch()} />
      ) : !version.data ? (
        <ListSkeleton />
      ) : (
        <ExamplesEditor
          key={`${version.data.id} ${draft}`}
          version={version.data}
          nextNumber={version.data.number + 1}
          readOnly={!writable || archived || (number !== latest && !chosen?.editing)}
          onEdit={() => setChosen({ number: version.data.number, editing: true })}
          onSaved={() => {
            setChosen(undefined);
            setDraft(draft + 1);
          }}
        />
      )}
      {renaming && <DatasetDialog dataset={dataset} onClose={() => setRenaming(false)} />}
    </>
  );
}
