"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Controller, useForm } from "react-hook-form";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import {
  defaultIndex,
  IndexFields,
  suggestedModel,
  useEmbeddingProviders,
} from "@/components/knowledge/index-fields";
import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { api } from "@/lib/api";
import {
  indexSchema,
  toIndexSettings,
  useEmbeddingModels,
  type KnowledgeBase,
} from "@/lib/knowledge";
import { useProjects } from "@/lib/queries";

const schema = indexSchema.safeExtend({
  project_id: z.string().min(1, "Choose a project."),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().max(2000),
});
type Values = z.infer<typeof schema>;

export function CreateKnowledgeBase({
  projectId,
  onClose,
}: {
  projectId?: string;
  onClose: () => void;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const projects = useProjects();
  const providers = useEmbeddingProviders();
  const models = useEmbeddingModels();
  const items = projects.data?.items ?? [];
  const only = providers.items.length === 1 ? providers.items[0] : undefined;
  const form = useForm<Values, unknown, Values>({
    resolver: zodResolver(schema),
    // Fills in the only possible choice once it is known.
    values: {
      ...defaultIndex,
      ...suggestedModel(only, models.data),
      provider_id: only?.id ?? "",
      project_id: projectId ?? (items.length === 1 ? items[0].id : ""),
      name: "",
      description: "",
    },
    resetOptions: { keepDirtyValues: true },
  });
  const create = useMutation({
    mutationFn: ({ project_id, name, description, ...index }: Values) =>
      api.post<KnowledgeBase>("/knowledge-bases", {
        project_id,
        name,
        description,
        ...toIndexSettings(index),
      }),
    onSuccess: (base) => {
      void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
      router.push(`/knowledge/${base.id}`);
    },
  });
  const loading = projects.isPending || models.isPending || !(providers.ready || providers.error);
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Create knowledge base"
      submitLabel="Create knowledge base"
      pending={create.isPending || create.isSuccess || loading}
      error={create.error ?? projects.error ?? models.error ?? providers.error}
      onSubmit={form.handleSubmit((values) => create.mutate(values))}
    >
      <TextField form={form} name="name" label="Name" autoFocus />
      <TextField form={form} name="description" label="Description (optional)" />
      <Controller
        control={form.control}
        name="project_id"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <FieldLabel htmlFor="knowledge-project">Project</FieldLabel>
            <Picker
              id="knowledge-project"
              value={field.value || null}
              onChange={field.onChange}
              options={items.map((p) => ({ value: p.id, label: p.name }))}
              placeholder="Choose a project"
              aria-invalid={fieldState.invalid}
            />
            {projects.isSuccess && items.length === 0 && (
              <FieldDescription>
                You have no projects. <Link href="/projects">Create one</Link> first.
              </FieldDescription>
            )}
            <FieldError errors={[fieldState.error]} />
          </Field>
        )}
      />
      <IndexFields form={form} />
    </FormDialog>
  );
}
