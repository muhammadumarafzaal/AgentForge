"use client";

import { useQueries } from "@tanstack/react-query";
import { CircleAlert } from "lucide-react";
import Link from "next/link";

import { PolicyLabel } from "@/components/mcp/labels";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldContent, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { errorMessage } from "@/lib/api";
import { mcpToolQuery, TOOL_LIMIT, useProjectTools } from "@/lib/mcp";

/** Chooses the MCP tools of an agent, by id, from those its project may use. */
export function AttachedMcpTools({
  projectId,
  value,
  error,
  onChange,
}: {
  projectId: string;
  value: string[];
  error?: string;
  onChange: (value: string[]) => void;
}) {
  const usable = useProjectTools(projectId);
  const tools = usable.data?.items ?? [];
  const missing = usable.isSuccess ? value.filter((id) => !tools.some((t) => t.id === id)) : [];
  const unavailable = useQueries({
    queries: missing.map((id) => ({ ...mcpToolQuery(id), retry: false })),
  });
  const toggle = (id: string, checked: boolean) =>
    onChange(checked ? [...value, id] : value.filter((other) => other !== id));

  return (
    <div className="space-y-4">
      <h3 className="text-sm font-medium">MCP tools</h3>
      {projectId === "" && (
        <p className="text-sm text-muted-foreground">Choose a project to see its MCP tools.</p>
      )}
      {usable.error && <FieldError>{errorMessage(usable.error)}</FieldError>}
      {usable.isSuccess && tools.length === 0 && missing.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No MCP tools are enabled for this project. Review them in the{" "}
          <Link href="/mcp" className="underline underline-offset-4">
            MCP Registry
          </Link>
          .
        </p>
      )}
      {tools.map((tool) => (
        <Field key={tool.id} orientation="horizontal">
          <Checkbox
            id={`mcp-${tool.id}`}
            checked={value.includes(tool.id)}
            onCheckedChange={(checked) => toggle(tool.id, checked)}
          />
          <FieldContent>
            <FieldLabel htmlFor={`mcp-${tool.id}`} className="font-mono break-all">
              {tool.model_name}
            </FieldLabel>
            <FieldDescription className="line-clamp-2">{tool.description}</FieldDescription>
            <span className="flex flex-wrap items-center gap-x-3 text-sm text-muted-foreground">
              <PolicyLabel policy={tool.policy} />
              {tool.policy === "require_approval" && "The run waits until an owner or admin decides."}
            </span>
          </FieldContent>
        </Field>
      ))}
      {missing.map((id, index) => (
        <Field key={id} orientation="horizontal">
          <Checkbox id={`mcp-${id}`} checked onCheckedChange={() => toggle(id, false)} />
          <FieldContent>
            <FieldLabel htmlFor={`mcp-${id}`} className="font-mono break-all">
              {unavailable[index]?.data?.model_name ?? "Removed tool"}
            </FieldLabel>
            <p className="flex items-start gap-1.5 text-sm text-warning">
              <CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
              Not available to this project now. Agents run without it. Remove it to save.
            </p>
          </FieldContent>
        </Field>
      ))}
      {error && <FieldError>{error}</FieldError>}
      {(usable.data?.total ?? 0) > TOOL_LIMIT && (
        <p className="text-sm text-muted-foreground">Only the first {TOOL_LIMIT} tools are listed.</p>
      )}
    </div>
  );
}
