"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { ProjectField, useDefaultProject } from "@/components/evaluation/project-field";
import { FormDialog } from "@/components/form-dialog";
import { TextField } from "@/components/text-field";
import { api } from "@/lib/api";
import type { Dataset } from "@/lib/evaluation";

const schema = z.object({
  project_id: z.string().min(1, "Choose a project."),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().max(2000),
});
type Values = z.infer<typeof schema>;

/** Create a dataset, or rename one. */
export function DatasetDialog({
  dataset,
  projectId,
  onClose,
  onSaved,
}: {
  dataset?: Dataset;
  projectId?: string;
  onClose: () => void;
  onSaved?: (dataset: Dataset) => void;
}) {
  const queryClient = useQueryClient();
  const defaultProject = useDefaultProject(projectId);
  const form = useForm<Values, unknown, Values>({
    resolver: zodResolver(schema),
    values: {
      project_id: dataset?.project_id ?? defaultProject,
      name: dataset?.name ?? "",
      description: dataset?.description ?? "",
    },
    resetOptions: { keepDirtyValues: true },
  });
  const save = useMutation({
    mutationFn: ({ name, description, project_id }: Values) =>
      dataset
        ? api.patch<Dataset>(`/datasets/${dataset.id}`, { name, description })
        : api.post<Dataset>("/datasets", { project_id, name, description }),
    onSuccess: async (saved) => {
      await queryClient.invalidateQueries({ queryKey: ["datasets"] });
      onSaved?.(saved);
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={dataset ? "Edit details" : "Create dataset"}
      submitLabel={dataset ? "Save" : "Create dataset"}
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <TextField form={form} name="name" label="Name" autoFocus />
      <TextField form={form} name="description" label="Description (optional)" />
      {!dataset && <ProjectField form={form} />}
    </FormDialog>
  );
}
