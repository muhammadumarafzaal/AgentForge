"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { Controller, useForm, useWatch } from "react-hook-form";
import { z } from "zod";

import { ConfigFields, useModelSupport } from "@/components/agents/config-fields";
import { KnowledgeFields } from "@/components/agents/knowledge-fields";
import { Picker } from "@/components/picker";
import { ListSkeleton, PageHeader } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field";
import { configSchema, defaultConfig, toConfig } from "@/lib/agent-form";
import { api, errorMessage, type Agent } from "@/lib/api";
import { useProjects } from "@/lib/queries";

const schema = configSchema.extend({
  project_id: z.string().min(1, "Choose a project."),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().max(2000),
});
type Values = z.infer<typeof schema>;

function NewAgent() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const requested = useSearchParams().get("project");
  const projects = useProjects();
  const items = projects.data?.items ?? [];
  const form = useForm<Values, unknown, Values>({
    resolver: zodResolver(schema),
    defaultValues: { ...defaultConfig, project_id: requested ?? "", name: "", description: "" },
  });
  const primary = useWatch({ control: form.control, name: "primary" });
  const projectId = useWatch({ control: form.control, name: "project_id" });
  const supports = useModelSupport(primary);
  const create = useMutation({
    mutationFn: ({ project_id, name, description, ...config }: Values) =>
      api.post<Agent>("/agents", {
        project_id,
        name,
        description,
        config: toConfig(config, supports),
      }),
    onSuccess: (agent) => {
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
      void queryClient.invalidateQueries({ queryKey: ["overview"] });
      router.push(`/agents/${agent.id}?tab=test`);
    },
  });

  return (
    <>
      <PageHeader title="Create agent" />
      <form noValidate onSubmit={form.handleSubmit((values) => create.mutate(values))}>
        <div className="mb-8 grid gap-x-8 lg:grid-cols-[10rem_1fr]">
          <h2 className="mb-4 font-medium">Details</h2>
          <FieldGroup className="max-w-2xl">
            <TextField form={form} name="name" label="Name" autoFocus />
            <TextField form={form} name="description" label="Description (optional)" />
            <Controller
              control={form.control}
              name="project_id"
              render={({ field, fieldState }) => (
                <Field data-invalid={fieldState.invalid}>
                  <FieldLabel htmlFor="project">Project</FieldLabel>
                  <Picker
                    id="project"
                    value={field.value || null}
                    onChange={(value) => {
                      field.onChange(value);
                      // Knowledge bases belong to a project.
                      form.setValue("knowledge_base_ids", []);
                    }}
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
          </FieldGroup>
        </div>
        <div className="border-t pt-8">
          <ConfigFields form={form}>
            <KnowledgeFields form={form} projectId={projectId} />
          </ConfigFields>
        </div>
        <div className="mt-8 flex items-center gap-3 border-t pt-5">
          <Button type="submit" disabled={create.isPending || create.isSuccess || !supports.ready}>
            Create agent
          </Button>
          {create.error && <FieldError>{errorMessage(create.error)}</FieldError>}
        </div>
      </form>
    </>
  );
}

export default function NewAgentPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <NewAgent />
    </Suspense>
  );
}
