"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain } from "lucide-react";
import Link from "next/link";
import { useDeferredValue, useState } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmButton } from "@/components/confirm-button";
import { FormDialog } from "@/components/form-dialog";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, errorMessage, type Page } from "@/lib/api";
import { formatDate, formatRelative } from "@/lib/format";
import type { Memory, MemoryNamespace } from "@/lib/knowledge";
import { useProjects } from "@/lib/queries";
import { useSession } from "@/lib/session";

const NAMESPACES: { value: MemoryNamespace; label: string }[] = [
  { value: "user", label: "About you" },
  { value: "agent", label: "Agent" },
  { value: "project", label: "Project" },
];

const schema = z.object({
  value: z.string().min(1, "Enter a value.").max(2000, "Enter at most 2,000 characters."),
  expires: z.string(),
});

/** The date in the viewer's time zone, as a date input expects it. */
function localDate(iso: string): string {
  const date = new Date(iso);
  const two = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
}

function EditMemory({ memory, onClose }: { memory: Memory; onClose: () => void }) {
  const queryClient = useQueryClient();
  const before = memory.expires_at ? localDate(memory.expires_at) : "";
  const form = useForm({
    resolver: zodResolver(schema),
    defaultValues: { value: memory.value, expires: before },
  });
  const save = useMutation({
    mutationFn: ({ value, expires }: z.infer<typeof schema>) =>
      api.patch(`/memories/${memory.id}`, {
        value,
        // An unchanged date keeps its exact time.
        ...(expires !== before && {
          expires_at: expires ? new Date(`${expires}T23:59:59`).toISOString() : null,
        }),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["memories"] });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Edit memory"
      description={memory.key}
      submitLabel="Save"
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <TextField form={form} name="value" label="Value" multiline />
      <TextField
        form={form}
        name="expires"
        label="Delete after"
        type="date"
        description="Leave empty to keep it until someone deletes it."
      />
    </FormDialog>
  );
}

export function MemoryList() {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const projects = useProjects();
  const [filters, setFilters] = useState({ project_id: "all", namespace: "all", q: "" });
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<Memory | null>(null);
  const active = useDeferredValue(filters);
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  for (const [name, value] of Object.entries(active))
    if (value && value !== "all") params.set(name, value);
  const memories = useQuery({
    queryKey: ["memories", params.toString()],
    queryFn: () => api.get<Page<Memory>>(`/memories?${params}`),
    placeholderData: (previous) => previous,
  });
  const remove = useMutation({
    mutationFn: (memory: Memory) => api.delete(`/memories/${memory.id}`),
    onSuccess: () => {
      setOffset(0);
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
      toast("Memory deleted");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const change = (name: keyof typeof filters) => (value: string) => {
    setFilters({ ...filters, [name]: value });
    setOffset(0);
  };
  const filtered = Boolean(active.q) || active.project_id !== "all" || active.namespace !== "all";
  const names = new Map(projects.data?.items.map((p) => [p.id, p.name]));

  return (
    <>
      <p className="mb-4 max-w-2xl text-sm text-muted-foreground">
        What agents remembered from earlier conversations. Memories about you are visible only to
        you.
      </p>
      <div className="mb-4 flex flex-wrap gap-2">
        <Input
          type="search"
          aria-label="Search memories"
          placeholder="Search memories"
          className="w-64"
          value={filters.q}
          onChange={(event) => change("q")(event.target.value)}
        />
        <Picker
          aria-label="Belongs to"
          className="w-40"
          value={filters.namespace}
          onChange={change("namespace")}
          options={[{ value: "all", label: "All kinds" }, ...NAMESPACES]}
        />
        <Picker
          aria-label="Project"
          className="w-48"
          value={filters.project_id}
          onChange={change("project_id")}
          options={[
            { value: "all", label: "All projects" },
            ...(projects.data?.items ?? []).map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
      </div>
      {memories.error ? (
        <ErrorState error={memories.error} onRetry={() => void memories.refetch()} />
      ) : !memories.data ? (
        <ListSkeleton />
      ) : memories.data.items.length === 0 ? (
        <EmptyState icon={Brain} title={filtered ? "No matching memories" : "No memories yet"}>
          {filtered
            ? "Try another search or filter."
            : "Turn on memory in an agent's configuration to let it remember facts."}
        </EmptyState>
      ) : (
        <>
          <ul className="divide-y rounded-lg border">
            {memories.data.items.map((memory) => {
              const label = NAMESPACES.find((n) => n.value === memory.namespace)?.label;
              return (
                <li key={memory.id} className="flex flex-wrap gap-x-4 gap-y-2 px-4 py-3">
                  <div className="min-w-0 flex-1 basis-64">
                    <p className="font-medium break-words">{memory.key}</p>
                    <p className="mt-0.5 text-sm break-words whitespace-pre-wrap">{memory.value}</p>
                    <p className="mt-1.5 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                      <span>{memory.agent_name ? `${label}: ${memory.agent_name}` : label}</span>
                      <span>{names.get(memory.project_id)}</span>
                      <span>Updated {formatRelative(memory.updated_at)}</span>
                      <span>
                        {memory.expires_at
                          ? `Deleted after ${formatDate(memory.expires_at)}`
                          : "Kept until deleted"}
                      </span>
                      {memory.source_run_id && (
                        <Link
                          href={`/runs/${memory.source_run_id}`}
                          className="underline underline-offset-4 hover:text-foreground"
                        >
                          Source run
                        </Link>
                      )}
                    </p>
                  </div>
                  {(memory.namespace === "user" || can("knowledge:write")) && (
                    <div className="flex items-start gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        aria-label={`Edit ${memory.key}`}
                        onClick={() => setEditing(memory)}
                      >
                        Edit
                      </Button>
                      <ConfirmButton
                        label="Delete"
                        aria-label={`Delete ${memory.key}`}
                        title="Delete this memory?"
                        description="Agents no longer see it. This cannot be undone."
                        onConfirm={() => remove.mutate(memory)}
                      />
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          <Pagination offset={offset} total={memories.data.total} onChange={setOffset} />
        </>
      )}
      {editing && <EditMemory memory={editing} onClose={() => setEditing(null)} />}
    </>
  );
}
