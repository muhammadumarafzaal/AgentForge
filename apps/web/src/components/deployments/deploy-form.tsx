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
import { api, type Agent, type Page } from "@/lib/api";
import {
  LIST_LIMIT,
  slugify,
  useAgentVersions,
  useInvalidate,
  type Deployment,
} from "@/lib/deployments";
import { useProjects } from "@/lib/queries";

export const requestsPerMinute = z
  .number("Enter a number.")
  .int("Enter a whole number.")
  .min(1, "Must be at least 1.")
  .max(6000, "Must be at most 6,000.");

const schema = z.object({
  agent_id: z.string().min(1, "Choose an agent."),
  agent_version_id: z.string(),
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

export function DeployForm({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const invalidate = useInvalidate("deployments");
  const agents = useQuery({
    queryKey: ["agents", "list", "deployable"],
    queryFn: () => api.get<Page<Agent>>(`/agents?limit=${LIST_LIMIT}`),
  });
  const projects = useProjects();
  const projectNames = new Map(projects.data?.items.map((p) => [p.id, p.name]));
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: { agent_id: "", agent_version_id: "", name: "", slug: "", note: "" },
  });
  const agentId = useWatch({ control: form.control, name: "agent_id" });
  const versions = useAgentVersions(agentId);
  const deploy = useMutation({
    mutationFn: ({ agent_version_id, ...values }: Values) =>
      api.post<Deployment>("/deployments", {
        ...values,
        agent_version_id: agent_version_id || null,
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
      title="Deploy an agent"
      description="Programs call the version you deploy. Versions saved later do not change it."
      submitLabel="Deploy"
      pending={deploy.isPending}
      error={deploy.error ?? agents.error ?? versions.error}
      onSubmit={form.handleSubmit((values) => deploy.mutate(values))}
    >
      <Controller
        control={form.control}
        name="agent_id"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <FieldLabel htmlFor="deploy-agent">Agent</FieldLabel>
            <Picker
              id="deploy-agent"
              value={field.value || null}
              aria-invalid={fieldState.invalid}
              placeholder={agents.data?.items.length === 0 ? "No agents yet" : "Choose an agent"}
              onChange={(id) => {
                field.onChange(id);
                form.setValue("agent_version_id", "");
                const agent = agents.data?.items.find((a) => a.id === id);
                if (agent && !form.formState.dirtyFields.name) {
                  form.setValue("name", agent.name);
                  suggestSlug(agent.name);
                }
              }}
              options={(agents.data?.items ?? []).map((a) => ({
                value: a.id,
                label: `${a.name} · ${projectNames.get(a.project_id) ?? "Project"}`,
              }))}
            />
            {fieldState.error && <FieldError>{fieldState.error.message}</FieldError>}
          </Field>
        )}
      />
      <Controller
        control={form.control}
        name="agent_version_id"
        render={({ field }) => (
          <Field>
            <FieldLabel htmlFor="deploy-version">Version</FieldLabel>
            <Picker
              id="deploy-version"
              value={field.value || versions.data?.items[0]?.id || null}
              onChange={field.onChange}
              disabled={!agentId}
              placeholder="Choose an agent first"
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
