"use client";

import Link from "next/link";
import { Controller, type FieldValues, type UseFormReturn } from "react-hook-form";

import { Picker } from "@/components/picker";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { useProjects } from "@/lib/queries";

type ProjectForm = { project_id: string };

/** The project something new belongs to. */
export function ProjectField<T extends FieldValues & ProjectForm>({
  form: typedForm,
}: {
  form: UseFormReturn<T, unknown, T>;
}) {
  const form = typedForm as unknown as UseFormReturn<ProjectForm, unknown, ProjectForm>;
  const projects = useProjects();
  return (
    <Controller
      control={form.control}
      name="project_id"
      render={({ field, fieldState }) => (
        <Field data-invalid={fieldState.invalid}>
          <FieldLabel htmlFor="evaluation-project">Project</FieldLabel>
          <Picker
            id="evaluation-project"
            value={field.value || null}
            onChange={field.onChange}
            options={(projects.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))}
            placeholder="Choose a project"
            aria-invalid={fieldState.invalid}
          />
          {projects.data?.items.length === 0 && (
            <FieldDescription>
              You have no projects. <Link href="/projects">Create one</Link> first.
            </FieldDescription>
          )}
          <FieldError errors={[fieldState.error]} />
        </Field>
      )}
    />
  );
}

/** The only project, or the one that is filtered by. */
export function useDefaultProject(filtered: string | undefined): string {
  const items = useProjects().data?.items ?? [];
  return filtered ?? (items.length === 1 ? items[0].id : "");
}
