"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { ConfigChanges } from "@/components/agents/config-changes";
import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { ErrorState, ListSkeleton } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import {
  LIST_LIMIT,
  agentVersionQuery,
  useAgentVersions,
  useInvalidate,
  useRevisions,
  type Deployment,
  type Revision,
} from "@/lib/deployments";
import { formatDate } from "@/lib/format";
import { useSession } from "@/lib/session";

/** What changes for callers when one version replaces another. */
function VersionChanges({
  before,
  after,
}: {
  before: { id: string; number: number };
  after: { id: string; number: number };
}) {
  const from = useQuery(agentVersionQuery(before.id));
  const to = useQuery(agentVersionQuery(after.id));
  const error = from.error ?? to.error;
  if (error)
    return (
      <ErrorState
        error={error}
        onRetry={() => {
          void from.refetch();
          void to.refetch();
        }}
      />
    );
  if (!from.data || !to.data) return <Skeleton className="h-20 w-full" />;
  return (
    <ConfigChanges
      before={{ label: `Version ${before.number}`, config: from.data.config }}
      after={{ label: `Version ${after.number}`, config: to.data.config }}
    />
  );
}

/** Puts another version live: a chosen one, or the one of the revision to go back to. */
export function GoLive({
  deployment,
  target,
  onClose,
}: {
  deployment: Deployment;
  target?: Revision;
  onClose: () => void;
}) {
  const invalidate = useInvalidate("deployments");
  const { live } = deployment;
  const versions = useAgentVersions(target ? "" : deployment.agent_id);
  const choices = versions.data?.items.filter((v) => v.id !== live.agent_version_id) ?? [];
  const [chosen, setChosen] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const picked = choices.find((v) => v.id === chosen) ?? choices[0];
  const next = target
    ? { id: target.agent_version_id, number: target.version }
    : picked && { id: picked.id, number: picked.number };
  const save = useMutation({
    mutationFn: () =>
      target
        ? api.post(`/deployments/${deployment.id}/rollback`, { revision: target.number, note })
        : api.post(`/deployments/${deployment.id}/revisions`, {
            agent_version_id: next?.id,
            note,
          }),
    onSuccess: async () => {
      await invalidate();
      onClose();
    },
  });
  const nothing = !target && versions.data && choices.length === 0;
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={target ? `Roll back to revision ${target.number}` : "Deploy another version"}
      description={
        nothing
          ? "The agent has no version other than the live one. Save a new version of the agent first."
          : target
            ? `Version ${target.version} goes live again for all callers. This adds a revision, so it can be undone.`
            : "The version goes live for all callers at once. Runs in progress finish on the old one."
      }
      submitLabel={target ? "Roll back" : "Deploy"}
      pending={save.isPending || !next}
      error={save.error ?? versions.error}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      {!nothing && (
        <>
          {!target && (
            <Field>
              <FieldLabel htmlFor="go-live-version">Version</FieldLabel>
              <Picker
                id="go-live-version"
                value={next?.id ?? null}
                onChange={setChosen}
                options={choices.map((v) => ({
                  value: v.id,
                  label: `Version ${v.number}${v.note ? `: ${v.note}` : ""}`,
                }))}
              />
            </Field>
          )}
          <Field>
            <FieldLabel htmlFor="go-live-note">Note (optional)</FieldLabel>
            <Input
              id="go-live-note"
              maxLength={500}
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </Field>
          {next && (
            <div className="max-h-72 overflow-y-auto">
              <VersionChanges
                before={{ id: live.agent_version_id, number: live.version }}
                after={next}
              />
            </div>
          )}
        </>
      )}
    </FormDialog>
  );
}

function RevisionRow({
  revision,
  previous,
  isLive,
  onRollBack,
}: {
  revision: Revision;
  previous?: Revision;
  isLive: boolean;
  onRollBack?: () => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-56 text-sm">
          <p className="flex flex-wrap items-center gap-2">
            <span className="font-medium">Revision {revision.number}</span>
            <span className="font-mono text-xs text-muted-foreground">v{revision.version}</span>
            {isLive && <Badge variant="secondary">Live</Badge>}
            {revision.rollback_of !== null && (
              <span className="text-xs text-muted-foreground">
                Rollback to revision {revision.rollback_of}
              </span>
            )}
          </p>
          {revision.note && <p className="break-words">{revision.note}</p>}
          <p className="text-xs text-muted-foreground">
            {revision.created_by_name ?? "Deleted user"}, {formatDate(revision.created_at)}
          </p>
        </div>
        {previous && (
          <Button
            variant="ghost"
            size="sm"
            aria-expanded={open}
            aria-label={`Changes in revision ${revision.number}`}
            onClick={() => setOpen(!open)}
          >
            {open ? "Hide changes" : "Show changes"}
          </Button>
        )}
        {onRollBack && (
          <Button
            variant="outline"
            size="sm"
            aria-label={`Roll back to revision ${revision.number}`}
            onClick={onRollBack}
          >
            Roll back
          </Button>
        )}
      </div>
      {open && previous && (
        <div className="mt-3">
          <VersionChanges
            before={{ id: previous.agent_version_id, number: previous.version }}
            after={{ id: revision.agent_version_id, number: revision.version }}
          />
        </div>
      )}
    </li>
  );
}

export function Revisions({ deployment }: { deployment: Deployment }) {
  const { can } = useSession();
  const revisions = useRevisions(deployment.id);
  const [target, setTarget] = useState<Revision | null>(null);
  if (revisions.error)
    return <ErrorState error={revisions.error} onRetry={() => void revisions.refetch()} />;
  if (!revisions.data) return <ListSkeleton />;
  const { items, total } = revisions.data;
  const { live } = deployment;
  return (
    <>
      <ol className="divide-y rounded-lg border">
        {items.map((revision, index) => (
          <RevisionRow
            key={revision.id}
            revision={revision}
            previous={items[index + 1]}
            isLive={revision.id === live.id}
            onRollBack={
              can("deployments:write") && revision.agent_version_id !== live.agent_version_id
                ? () => setTarget(revision)
                : undefined
            }
          />
        ))}
      </ol>
      {total > LIST_LIMIT && (
        <p className="mt-2 text-sm text-muted-foreground">
          The latest {LIST_LIMIT} of {total} revisions are listed.
        </p>
      )}
      {target && (
        <GoLive deployment={deployment} target={target} onClose={() => setTarget(null)} />
      )}
    </>
  );
}
