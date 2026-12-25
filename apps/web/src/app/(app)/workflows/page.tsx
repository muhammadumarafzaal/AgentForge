"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Workflow as WorkflowIcon } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useDeferredValue, useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api, type Page, type Workflow } from "@/lib/api";
import { formatRelative } from "@/lib/format";
import { useProjects } from "@/lib/queries";
import { useSession } from "@/lib/session";
import { starterDefinition } from "@/lib/workflow";

const schema = z.object({
  project_id: z.string().min(1, "Choose a project."),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().max(2000),
});
type Values = z.infer<typeof schema>;

function CreateDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const projects = useProjects();
  const items = projects.data?.items ?? [];
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: { project_id: "", name: "", description: "" },
  });
  const create = useMutation({
    mutationFn: (values: Values) =>
      api.post<Workflow>("/workflows", { ...values, definition: starterDefinition() }),
    onSuccess: (workflow) => {
      void queryClient.invalidateQueries({ queryKey: ["workflows"] });
      router.push(`/workflows/${workflow.id}`);
    },
  });
  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Create workflow"
      submitLabel="Create workflow"
      pending={create.isPending || create.isSuccess}
      error={create.error}
      onSubmit={form.handleSubmit((values) => create.mutate(values))}
    >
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
    </FormDialog>
  );
}

export default function WorkflowsPage() {
  const { can } = useSession();
  const projects = useProjects();
  const [creating, setCreating] = useState(false);
  const [search, setSearch] = useState("");
  const [archived, setArchived] = useState("active");
  const [offset, setOffset] = useState(0);
  const q = useDeferredValue(search);
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (q) params.set("q", q);
  if (archived === "archived") params.set("archived", "true");
  const workflows = useQuery({
    queryKey: ["workflows", "list", params.toString()],
    queryFn: () => api.get<Page<Workflow>>(`/workflows?${params}`),
    placeholderData: (previous) => previous,
  });
  const names = new Map(projects.data?.items.map((p) => [p.id, p.name]));
  const createButton = can("agents:write") && (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden /> Create workflow
    </Button>
  );
  const filtered = Boolean(q) || archived === "archived";

  return (
    <>
      <PageHeader title="Workflow Studio" actions={createButton} />
      <div className="mb-4 flex flex-wrap gap-2">
        <Input
          type="search"
          aria-label="Search workflows"
          placeholder="Search workflows"
          className="w-64"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
        />
        <Picker
          aria-label="Show"
          className="w-36"
          value={archived}
          onChange={(value) => {
            setArchived(value);
            setOffset(0);
          }}
          options={[
            { value: "active", label: "Active" },
            { value: "archived", label: "Archived" },
          ]}
        />
      </div>
      {workflows.error ? (
        <ErrorState error={workflows.error} onRetry={() => void workflows.refetch()} />
      ) : !workflows.data ? (
        <ListSkeleton />
      ) : workflows.data.items.length === 0 ? (
        <EmptyState
          icon={WorkflowIcon}
          title={filtered ? "No matching workflows" : "No workflows yet"}
          action={!filtered && createButton}
        >
          {!filtered &&
            "A workflow connects agents, models, tools and approvals into steps that run in order."}
        </EmptyState>
      ) : (
        <>
          <ul className="divide-y rounded-lg border">
            {workflows.data.items.map((workflow) => (
              <li key={workflow.id}>
                <Link
                  href={`/workflows/${workflow.id}`}
                  className="flex items-center gap-4 px-4 py-3 outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
                >
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">{workflow.name}</span>
                    <span className="ml-2 font-mono text-xs text-muted-foreground">
                      v{workflow.latest_version}
                    </span>
                    {workflow.description && (
                      <span className="block truncate text-sm text-muted-foreground">
                        {workflow.description}
                      </span>
                    )}
                  </span>
                  <span className="hidden text-sm text-muted-foreground sm:block">
                    {names.get(workflow.project_id)}
                  </span>
                  <span className="text-sm whitespace-nowrap text-muted-foreground">
                    {formatRelative(workflow.updated_at)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          <Pagination offset={offset} total={workflows.data.total} onChange={setOffset} />
        </>
      )}
      {creating && <CreateDialog open onOpenChange={setCreating} />}
    </>
  );
}
