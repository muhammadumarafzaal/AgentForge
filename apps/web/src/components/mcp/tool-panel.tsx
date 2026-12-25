"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { ChevronRight, CircleAlert } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";

import { POLICIES, PolicyLabel, ToolState } from "@/components/mcp/labels";
import { SchemaView } from "@/components/mcp/schema-view";
import { TryTool } from "@/components/mcp/try-tool";
import { Picker } from "@/components/picker";
import { ErrorState, ListSkeleton } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { diffConfigs } from "@/lib/agent-form";
import { api, errorMessage } from "@/lib/api";
import {
  mcpToolQuery,
  useInvalidateMcp,
  type ApprovalPolicy,
  type McpServer,
  type McpTool,
  type McpToolSummary,
} from "@/lib/mcp";
import { useProjects } from "@/lib/queries";
import { cn } from "cn";

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-3">
      <h3 className="text-sm font-medium">{title}</h3>
      {children}
    </section>
  );
}

function ChangeWarning({ tool }: { tool: McpTool }) {
  if (!tool.changed || !tool.reviewed_definition) return null;
  const changes = diffConfigs(tool.reviewed_definition, {
    description: tool.description,
    input_schema: tool.input_schema,
    annotations: tool.untrusted_annotations,
  });
  return (
    <div role="alert" className="rounded-md border border-warning/40 px-4 py-3 text-sm">
      <p className="flex items-center gap-2 font-medium text-warning">
        <CircleAlert className="size-4 shrink-0" aria-hidden />
        The server changed this tool after it was reviewed
      </p>
      <p className="mt-1 text-muted-foreground">
        Agents cannot use it until you review the new definition and enable it again.
      </p>
      <dl className="mt-3 space-y-3">
        {changes.map((change) => (
          <div key={change.path}>
            <dt className="font-mono text-xs">{change.path}</dt>
            <dd className="mt-1 grid gap-2 sm:grid-cols-2">
              {[
                ["Reviewed", change.before],
                ["Now", change.after],
              ].map(([label, value]) => (
                <div key={label} className="min-w-0 rounded-md bg-muted/60 px-3 py-2">
                  <span className="text-xs text-muted-foreground">{label}</span>
                  <p className="break-words whitespace-pre-wrap">{value}</p>
                </div>
              ))}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function ProjectAccess({
  tool,
  disabled,
  onChange,
}: {
  tool: McpTool;
  disabled: boolean;
  onChange: (projectIds: string[] | null) => void;
}) {
  const projects = useProjects();
  const id = `projects-${tool.id}`;
  return (
    <Field>
      <FieldLabel htmlFor={id}>Projects</FieldLabel>
      <Picker
        id={id}
        value={tool.restricted ? "selected" : "all"}
        disabled={disabled}
        onChange={(value) => onChange(value === "all" ? null : [])}
        options={[
          { value: "all", label: "All projects" },
          { value: "selected", label: "Selected projects" },
        ]}
      />
      {tool.restricted && (
        <div className="space-y-2 pt-1">
          {projects.data?.items.map((project) => (
            <Field key={project.id} orientation="horizontal">
              <Checkbox
                id={`${id}-${project.id}`}
                checked={tool.project_ids.includes(project.id)}
                disabled={disabled}
                onCheckedChange={(checked) =>
                  onChange(
                    checked
                      ? [...tool.project_ids, project.id]
                      : tool.project_ids.filter((value) => value !== project.id),
                  )
                }
              />
              <FieldLabel htmlFor={`${id}-${project.id}`} className="font-normal">
                {project.name}
              </FieldLabel>
            </Field>
          ))}
          {tool.project_ids.length === 0 && (
            <FieldDescription>No project can use this tool yet.</FieldDescription>
          )}
        </div>
      )}
    </Field>
  );
}

function Controls({ tool }: { tool: McpTool }) {
  const invalidate = useInvalidateMcp();
  const update = useMutation({
    mutationFn: (changes: Record<string, unknown>) => api.patch(`/mcp-tools/${tool.id}`, changes),
    onError: (error) => toast.error(errorMessage(error)),
    // Also after a failure: the tool may have changed since it was loaded.
    onSettled: () => invalidate(),
  });
  return (
    <div className="space-y-4">
      <div className="grid gap-5 sm:grid-cols-2">
        <Field>
          <FieldLabel htmlFor={`policy-${tool.id}`}>When an agent or workflow calls it</FieldLabel>
          <Picker
            id={`policy-${tool.id}`}
            value={tool.policy}
            disabled={update.isPending}
            onChange={(policy) => update.mutate({ policy })}
            options={(Object.keys(POLICIES) as ApprovalPolicy[]).map((value) => ({
              value,
              label: POLICIES[value],
            }))}
          />
          {tool.policy === "require_approval" && (
            <FieldDescription>
              The run waits until an owner or admin approves the exact call.
            </FieldDescription>
          )}
        </Field>
        <ProjectAccess
          tool={tool}
          disabled={update.isPending}
          onChange={(project_ids) => update.mutate({ project_ids })}
        />
      </div>
      {tool.enabled ? (
        <Button
          variant="outline"
          size="sm"
          disabled={update.isPending}
          onClick={() => update.mutate({ enabled: false })}
        >
          Disable tool
        </Button>
      ) : (
        <Button
          size="sm"
          disabled={update.isPending || tool.stale}
          onClick={() => update.mutate({ enabled: true, schema_hash: tool.schema_hash })}
        >
          {tool.changed ? "Accept changes and enable" : "Enable tool"}
        </Button>
      )}
    </div>
  );
}

const HINTS: [string, string, string][] = [
  ["read_only_hint", "Read only", "Changes data"],
  ["destructive_hint", "Destructive", "Not destructive"],
  ["idempotent_hint", "Safe to repeat", "Not safe to repeat"],
  ["open_world_hint", "Reaches other systems", "Stays in its own system"],
];

function ServerClaims({ annotations }: { annotations: Record<string, unknown> }) {
  const claims = HINTS.filter(([key]) => typeof annotations[key] === "boolean");
  if (claims.length === 0) return null;
  return (
    <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
      The server claims, unverified:
      {claims.map(([key, yes, no]) => (
        <Badge key={key} variant="outline">
          {annotations[key] ? yes : no}
        </Badge>
      ))}
    </p>
  );
}

function ToolDetail({ id, canManage, callable }: { id: string; canManage: boolean; callable: boolean }) {
  const { data: tool, error, refetch } = useQuery(mcpToolQuery(id));
  if (error) return <ErrorState error={error} onRetry={() => void refetch()} />;
  if (!tool) return <ListSkeleton rows={2} />;
  return (
    <div className="space-y-6">
      <ChangeWarning tool={tool} />
      <div className="space-y-2">
        <p className="text-sm break-words whitespace-pre-wrap">
          {tool.description || "The server gives no description."}
        </p>
        <p className="text-sm break-words text-muted-foreground">
          Models see it as <code className="font-mono text-[13px]">{tool.model_name}</code>
        </p>
        <ServerClaims annotations={tool.untrusted_annotations} />
      </div>
      <Part title="Parameters">
        <SchemaView schema={tool.input_schema} />
      </Part>
      {canManage && !tool.stale && (
        <>
          <Part title="Access">
            <Controls tool={tool} />
          </Part>
          {callable && tool.policy !== "deny" && (
            <Part title="Try it">
              <TryTool tool={tool} />
            </Part>
          )}
        </>
      )}
    </div>
  );
}

export function ToolRow({
  tool,
  server,
  canManage,
}: {
  tool: McpToolSummary;
  server: McpServer;
  canManage: boolean;
}) {
  const [open, setOpen] = useState(false);
  const panel = `tool-${tool.id}`;
  return (
    <li>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panel}
        onClick={() => setOpen(!open)}
        className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-left outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="flex min-w-0 flex-1 basis-64 items-start gap-2">
          <ChevronRight
            className={cn(
              "mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform",
              open && "rotate-90",
            )}
            aria-hidden
          />
          <span className="min-w-0">
            <span className="block font-mono text-[13px] font-medium break-words">{tool.name}</span>
            <span className="block truncate text-sm text-muted-foreground">{tool.description}</span>
          </span>
        </span>
        <span className="flex flex-wrap gap-x-4 gap-y-1 pl-6 sm:pl-0">
          {tool.enabled && <PolicyLabel policy={tool.policy} />}
          <ToolState tool={tool} />
        </span>
      </button>
      {open && (
        <div id={panel} className="border-t bg-card px-4 py-5 sm:pl-10">
          <ToolDetail id={tool.id} canManage={canManage} callable={server.enabled} />
        </div>
      )}
    </li>
  );
}
