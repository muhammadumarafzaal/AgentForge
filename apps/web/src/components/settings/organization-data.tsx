"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { ErrorState, ListSkeleton } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { api, errorMessage, type DataExport } from "@/lib/api";
import { download } from "@/lib/download";
import { formatDate } from "@/lib/format";
import { formatBytes } from "@/lib/knowledge";
import { useSession } from "@/lib/session";

const EXPORTS = "/organizations/current/exports";
const DELETION = "/organizations/current/deletion";

const isPending = (exports: DataExport[] | undefined) =>
  Boolean(exports?.some(({ status }) => status === "pending"));

function describe({ status, size_bytes, expires_at }: DataExport): string {
  if (status === "pending") return "Being prepared. You can leave this page.";
  if (status === "failed") return "Failed. Request a new export.";
  return `${formatBytes(size_bytes ?? 0)}, available until ${formatDate(expires_at)}`;
}

export function ExportSettings() {
  const { organization } = useSession();
  const queryClient = useQueryClient();
  const queryKey = ["data-exports", organization.organization_id];
  const exports = useQuery({
    queryKey,
    queryFn: () => api.get<DataExport[]>(EXPORTS),
    refetchInterval: ({ state }) => (isPending(state.data) ? 3000 : false),
  });
  const request = useMutation({
    mutationFn: () => api.post<DataExport>(EXPORTS),
    onSettled: () => queryClient.invalidateQueries({ queryKey }),
  });
  const save = useMutation({
    mutationFn: (id: string) => download(`${EXPORTS}/${id}/download`, "agentforge-export.zip"),
    onError: (error) => void toast.error(errorMessage(error)),
  });
  return (
    <section aria-labelledby="export" className="max-w-2xl space-y-3">
      <h2 id="export" className="font-medium">
        Export data
      </h2>
      <p className="text-sm text-muted-foreground">
        A ZIP archive with the agents, workflows, runs, documents and settings that you can see in
        this organization. It contains a list of what is left out, such as passwords and keys.
      </p>
      {exports.error ? (
        <ErrorState error={exports.error} onRetry={() => void exports.refetch()} />
      ) : !exports.data ? (
        <ListSkeleton rows={1} />
      ) : (
        exports.data.length > 0 && (
          <ul className="divide-y rounded-lg border" aria-live="polite">
            {exports.data.map((item) => (
              <li key={item.id} className="flex items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium">Export of {formatDate(item.created_at)}</p>
                  <p className="text-sm text-muted-foreground">{describe(item)}</p>
                </div>
                {item.status === "ready" && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={save.isPending}
                    onClick={() => save.mutate(item.id)}
                  >
                    Download
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )
      )}
      {request.error && (
        <p role="alert" className="text-sm text-destructive">
          {errorMessage(request.error)}
        </p>
      )}
      <Button
        variant="outline"
        disabled={request.isPending || !exports.data || isPending(exports.data)}
        onClick={() => request.mutate()}
      >
        Request export
      </Button>
    </section>
  );
}

/** Stops a scheduled deletion. */
export function useKeepOrganization() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.delete(DELETION),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["session"] });
      toast.success("The organization will not be deleted");
    },
    onError: (error) => void toast.error(errorMessage(error)),
  });
}

function DeleteDialog({ onClose }: { onClose: () => void }) {
  const { organization } = useSession();
  const queryClient = useQueryClient();
  const name = organization.organization_name;
  const form = useForm({
    resolver: zodResolver(
      z.object({
        name: z.literal(name, "This is not the name of the organization."),
        password: z.string().min(1, "Enter your password."),
      }),
    ),
    defaultValues: { name: "", password: "" },
  });
  const remove = useMutation({
    mutationFn: (values: { name: string; password: string }) => api.post(DELETION, values),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["session"] });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Delete ${name}?`}
      description="Everyone loses access, and all projects, agents, documents and runs are removed for good after seven days. Until then, any owner can stop it."
      submitLabel="Delete organization"
      destructive
      pending={remove.isPending}
      error={remove.error}
      onSubmit={form.handleSubmit((values) => remove.mutate(values))}
    >
      <TextField form={form} name="name" label={`Type ${name} to confirm`} autoComplete="off" />
      <TextField
        form={form}
        name="password"
        label="Your password"
        type="password"
        autoComplete="current-password"
      />
    </FormDialog>
  );
}

export function DeleteSettings() {
  const { organization } = useSession();
  const [open, setOpen] = useState(false);
  const keep = useKeepOrganization();
  return (
    <section aria-labelledby="delete" className="max-w-2xl space-y-3">
      <h2 id="delete" className="font-medium">
        Delete organization
      </h2>
      {organization.deletion_at ? (
        <>
          <p className="text-sm text-muted-foreground">
            The organization and all of its data will be deleted after{" "}
            {formatDate(organization.deletion_at)}.
          </p>
          <Button variant="outline" disabled={keep.isPending} onClick={() => keep.mutate()}>
            Keep the organization
          </Button>
        </>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            Removes the organization with everything in it after seven days. Accounts of its members
            stay.
          </p>
          <Button variant="destructive" onClick={() => setOpen(true)}>
            Delete organization
          </Button>
        </>
      )}
      {open && <DeleteDialog onClose={() => setOpen(false)} />}
    </section>
  );
}

/** Warns everyone in an organization that is about to be deleted. */
export function DeletionNotice() {
  const { organization, can } = useSession();
  const keep = useKeepOrganization();
  if (!organization.deletion_at) return null;
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b bg-card px-4 py-2 text-sm md:px-8"
    >
      <Trash2 className="size-4 shrink-0 text-destructive" aria-hidden />
      <p className="min-w-0 flex-1 basis-56">
        {organization.organization_name} and all of its data will be deleted after{" "}
        {formatDate(organization.deletion_at)}.
      </p>
      {can("org:manage") && (
        <button
          type="button"
          className="font-medium underline underline-offset-4"
          disabled={keep.isPending}
          onClick={() => keep.mutate()}
        >
          Keep it
        </button>
      )}
    </div>
  );
}
