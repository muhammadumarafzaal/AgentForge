"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Picker } from "@/components/picker";
import { StatusLabel } from "@/components/run-status";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { api, errorMessage } from "@/lib/api";
import { formatDuration } from "@/lib/format";
import { buildArguments, schemaFields, type FormValues, type SchemaField } from "@/lib/json-schema";
import type { McpTool, McpTrial } from "@/lib/mcp";

const NOT_SENT = "";

function ArgumentField({
  id,
  field,
  value,
  error,
  onChange,
}: {
  id: string;
  field: SchemaField;
  value: string;
  error?: string;
  onChange: (value: string) => void;
}) {
  const shared = { id, value, "aria-invalid": Boolean(error) };
  const options =
    field.kind === "boolean"
      ? ["true", "false"].map((option) => ({ value: option, label: option }))
      : field.choices.map((choice, index) => ({
          value: String(index),
          label: typeof choice === "string" ? choice : JSON.stringify(choice),
        }));
  return (
    <Field data-invalid={Boolean(error)}>
      <FieldLabel htmlFor={id} className="font-mono text-[13px]">
        {field.name}
        {!field.required && (
          <span className="font-sans font-normal text-muted-foreground">optional</span>
        )}
      </FieldLabel>
      {field.kind === "boolean" || field.kind === "choice" ? (
        <Picker
          id={id}
          value={value}
          onChange={onChange}
          options={field.required ? options : [{ value: NOT_SENT, label: "Not sent" }, ...options]}
        />
      ) : field.kind === "json" ? (
        <Textarea
          {...shared}
          className="font-mono text-[13px]"
          placeholder="JSON"
          onChange={(event) => onChange(event.target.value)}
        />
      ) : (
        <Input
          {...shared}
          {...(field.kind === "number" && { type: "number", step: "any" })}
          autoComplete="off"
          onChange={(event) => onChange(event.target.value)}
        />
      )}
      {error ? (
        <FieldError>{error}</FieldError>
      ) : (
        field.description && <FieldDescription>{field.description}</FieldDescription>
      )}
    </Field>
  );
}

/** Calls the tool once. The person who presses the button is the approval. */
export function TryTool({ tool }: { tool: McpTool }) {
  const fields = schemaFields(tool.input_schema);
  const [values, setValues] = useState<FormValues>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const path = `/mcp-tools/${tool.id}/calls`;
  const call = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post<McpTrial>(path, { arguments: body }),
  });
  const result = useQuery({
    queryKey: ["mcp-trial", call.data?.id],
    queryFn: () => api.get<McpTrial>(`${path}/${call.data?.id}`),
    enabled: Boolean(call.data),
    refetchInterval: ({ state }) => (state.data?.status === "running" && !state.error ? 500 : false),
  });
  const trial = result.data ?? call.data;
  const error = call.error ?? result.error;
  const running = call.isPending || (trial?.status === "running" && !error);

  function submit(event: FormEvent) {
    event.preventDefault();
    const built = buildArguments(fields, values);
    setErrors(built.errors);
    if (Object.keys(built.errors).length === 0) call.mutate(built.arguments);
  }

  return (
    <form onSubmit={submit} noValidate className="space-y-4">
      <p className="text-sm text-muted-foreground">
        This calls the real tool on the server, with whatever effect it has.
      </p>
      {fields.length > 0 && (
        <FieldGroup className="max-w-xl">
          {fields.map((field) => (
            <ArgumentField
              key={field.name}
              id={`try-${tool.id}-${field.name}`}
              field={field}
              value={values[field.name] ?? ""}
              error={errors[field.name]}
              onChange={(value) => setValues((current) => ({ ...current, [field.name]: value }))}
            />
          ))}
        </FieldGroup>
      )}
      <Button type="submit" variant="outline" size="sm" disabled={running}>
        {running ? "Calling…" : "Call tool"}
      </Button>
      {error ? <FieldError>{errorMessage(error)}</FieldError> : null}
      {trial && !error && (
        <section aria-label="Result" aria-live="polite" className="rounded-md border">
          <div className="flex items-center gap-3 px-3 py-2">
            <StatusLabel status={trial.status} />
            {trial.latency_ms !== null && (
              <span className="text-xs text-muted-foreground tabular-nums">
                {formatDuration(trial.latency_ms)}
              </span>
            )}
          </div>
          {trial.output && (
            <pre
              tabIndex={0}
              className="max-h-80 overflow-auto border-t px-3 py-2 font-mono text-xs break-words whitespace-pre-wrap"
            >
              {trial.output}
            </pre>
          )}
        </section>
      )}
    </form>
  );
}
