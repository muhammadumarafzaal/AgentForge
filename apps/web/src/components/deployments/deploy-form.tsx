"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { Controller, useForm, useWatch } from "react-hook-form";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { api, type Agent, type Page, type Workflow } from "@/lib/api";
import {
  LIST_LIMIT,
  slugify,
  useInvalidate,
  useVersions,
  type Deployment,
} from "@/lib/deployments";
import { useProjects } from "@/lib/queries";

export const requestsPerMinute = z
  .number("Enter a number.")
  .int("Enter a whole number.")
  .min(1, "Must be at least 1.")
  .max(6000, "Must be at most 6,000.");

const schema = z.object({
  kind: z.enum(["agent", "workflow"]),
  target_id: z.string().min(1, "Choose what to deploy."),
  version_id: z.string(),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  slug: z
    .string()
    .trim()
    .min(3, "Use at least 3 characters.")
    .max(63, "Use at most 63 characters.")
    .regex(/^[a-z0-9]+(-[a-z0-9]+)*$/, "Use lower-case letters, digits and single hyphens."),
  note: z.string().trim().max(500),
});
type Values = z.infer<typeof schema>;

const KINDS = [
  { value: "agent", label: "Agent" },
  { value: "workflow", label: "Workflow" },
];

export function DeployForm({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const invalidate = useInvalidate("deployments");
  const projects = useProjects();
  const projectNames = new Map(projects.data?.items.map((p) => [p.id, p.name]));
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: {
      kind: "agent",
      target_id: "",
      version_id: "",
      name: "",
      slug: "",
      note: "",
    },
  });
  const [kind, targetId] = useWatch({ control: form.control, name: ["kind", "target_id"] });
  const targets = useQuery({
    queryKey: [`${kind}s`, "list", "deployable"],
    queryFn: () => api.get<Page<Agent | Workflow>>(`/${kind}s?limit=${LIST_LIMIT}`),
  });
  const versions = useVersions(targetId ? { kind, id: targetId } : null);
  const deploy = useMutation({
    mutationFn: ({ kind, target_id, version_id, ...values }: Values) =>
      api.post<Deployment>("/deployments", {
        ...values,
        [`${kind}_id`]: target_id,
        version_id: version_id || null,
      }),
    onSuccess: async (created) => {
      await invalidate();
      router.push(`/deployments/${created.id}`);
    },
  });

  function suggestSlug(name: string) {
    if (!form.formState.dirtyFields.slug) form.setValue("slug", slugify(name));
  }

  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Create a deployment"
      description="Programs call the version you deploy. Versions saved later do not change it."
      submitLabel="Deploy"
      pending={deploy.isPending}
      error={deploy.error ?? targets.error ?? versions.error}
      onSubmit={form.handleSubmit((values) => deploy.mutate(values))}
    >
      <Controller
        control={form.control}
        name="kind"
        render={({ field }) => (
          <Field>
            <FieldLabel htmlFor="deploy-kind">Type</FieldLabel>
            <Picker
              id="deploy-kind"
              value={field.value}
              onChange={(value) => {
                field.onChange(value);
                form.resetField("target_id");
                form.resetField("version_id");
              }}
              options={KINDS}
            />
          </Field>
        )}
      />
      <Controller
        control={form.control}
        name="target_id"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <FieldLabel htmlFor="deploy-target">
              {kind === "agent" ? "Agent" : "Workflow"}
            </FieldLabel>
            <Picker
              id="deploy-target"
              value={field.value || null}
              aria-invalid={fieldState.invalid}
              placeholder={
                targets.data?.items.length === 0
                  ? `No ${kind}s yet`
                  : `Choose ${kind === "agent" ? "an agent" : "a workflow"}`
              }
              onChange={(id) => {
                field.onChange(id);
                form.setValue("version_id", "");
                const target = targets.data?.items.find((t) => t.id === id);
                if (target && !form.formState.dirtyFields.name) {
                  form.setValue("name", target.name);
                  suggestSlug(target.name);
                }
              }}
              options={(targets.data?.items ?? []).map((t) => ({
                value: t.id,
                label: `${t.name} · ${projectNames.get(t.project_id) ?? "Project"}`,
              }))}
            />
            {fieldState.error && <FieldError>{fieldState.error.message}</FieldError>}
          </Field>
        )}
      />
      <Controller
        control={form.control}
        name="version_id"
        render={({ field }) => (
          <Field>
            <FieldLabel htmlFor="deploy-version">Version</FieldLabel>
            <Picker
              id="deploy-version"
              value={field.value || versions.data?.items[0]?.id || null}
              onChange={field.onChange}
              disabled={!targetId}
              placeholder={`Choose ${kind === "agent" ? "an agent" : "a workflow"} first`}
              options={(versions.data?.items ?? []).map((v, index) => ({
                value: v.id,
                label: `Version ${v.number}${index === 0 ? " (latest)" : ""}`,
              }))}
            />
          </Field>
        )}
      />
      <TextField
        form={form}
        name="name"
        label="Name"
        onInput={(event) => suggestSlug(event.currentTarget.value)}
      />
      <TextField
        form={form}
        name="slug"
        label="Address"
        className="font-mono text-[13px]"
        description="Part of the URL that programs call. It cannot be changed later."
      />
      <TextField form={form} name="note" label="Note (optional)" />
      <FieldDescription>
        Calling the deployment needs an API key, which an administrator creates.
      </FieldDescription>
    </FormDialog>
  );
}
