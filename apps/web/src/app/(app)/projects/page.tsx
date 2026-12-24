"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Archive, FolderKanban, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Field, FieldError, FieldLabel } from "@/components/ui/field";
import { api, errorMessage, type Project } from "@/lib/api";
import { formatRelative } from "@/lib/format";
import { useProjects, useWorkspaces } from "@/lib/queries";
import { useSession } from "@/lib/session";

const schema = z.object({
  workspace_id: z.string().min(1, "Choose a workspace."),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().max(2000),
});

function CreateProject({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const workspaces = useWorkspaces();
  const form = useForm({
    resolver: zodResolver(schema),
    values: { workspace_id: workspaces.data?.[0]?.id ?? "", name: "", description: "" },
    resetOptions: { keepDirtyValues: true },
  });
  const create = useMutation({
    mutationFn: (values: z.infer<typeof schema>) => api.post<Project>("/projects", values),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["projects"] });
      void queryClient.invalidateQueries({ queryKey: ["overview"] });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Create project"
      submitLabel="Create project"
      // The workspace is chosen for you when there is only one, so wait until it is known.
      pending={create.isPending || workspaces.isPending}
      error={create.error ?? workspaces.error}
      onSubmit={form.handleSubmit((values) => create.mutate(values))}
    >
      <TextField form={form} name="name" label="Name" autoFocus />
      <TextField form={form} name="description" label="Description (optional)" multiline />
      {(workspaces.data?.length ?? 0) > 1 && (
        <Controller
          control={form.control}
          name="workspace_id"
          render={({ field, fieldState }) => (
            <Field>
              <FieldLabel htmlFor="workspace">Workspace</FieldLabel>
              <Picker
                id="workspace"
                value={field.value}
                onChange={field.onChange}
                options={(workspaces.data ?? []).map((w) => ({ value: w.id, label: w.name }))}
              />
              <FieldError errors={[fieldState.error]} />
            </Field>
          )}
        />
      )}
    </FormDialog>
  );
}

export default function ProjectsPage() {
  const { can } = useSession();
  const canWrite = can("projects:write");
  const queryClient = useQueryClient();
  const [creating, setCreating] = useState(false);
  const projects = useProjects();
  const setArchived = useMutation({
    mutationFn: ({ id, archived }: { id: string; archived: boolean }) =>
      api.patch(`/projects/${id}`, { archived }),
    onSuccess: (_, { id, archived }) => {
      void queryClient.invalidateQueries({ queryKey: ["projects"] });
      if (archived)
        toast("Project archived", {
          action: { label: "Undo", onClick: () => setArchived.mutate({ id, archived: false }) },
        });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const createButton = canWrite && (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden /> Create project
    </Button>
  );

  return (
    <>
      <PageHeader
        title="Projects"
        description="Group the agents that belong together."
        actions={createButton}
      />
      {projects.error ? (
        <ErrorState error={projects.error} onRetry={() => void projects.refetch()} />
      ) : !projects.data ? (
        <ListSkeleton />
      ) : projects.data.items.length === 0 ? (
        <EmptyState icon={FolderKanban} title="No projects yet" action={createButton}>
          An agent always belongs to a project, so start by creating one.
        </EmptyState>
      ) : (
        <ul className="divide-y rounded-lg border">
          {projects.data.items.map((project) => (
            <li key={project.id} className="relative flex items-center gap-4 px-4 py-3 hover:bg-accent/40">
              <div className="min-w-0 flex-1">
                <Link
                  href={`/agents?project=${project.id}`}
                  className="font-medium outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring"
                >
                  {project.name}
                </Link>
                {project.description && (
                  <p className="truncate text-sm text-muted-foreground">{project.description}</p>
                )}
              </div>
              <span className="text-sm whitespace-nowrap text-muted-foreground">
                Updated {formatRelative(project.updated_at)}
              </span>
              {canWrite && (
                <Button
                  variant="ghost"
                  size="icon"
                  className="relative"
                  aria-label={`Archive ${project.name}`}
                  onClick={() => setArchived.mutate({ id: project.id, archived: true })}
                >
                  <Archive />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {creating && <CreateProject onClose={() => setCreating(false)} />}
    </>
  );
}
