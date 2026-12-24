"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";

import { MockBadge, StatusLabel } from "@/components/run-status";
import { ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { RunActions, RunResult } from "@/components/workflows/run-result";
import { api, errorMessage, type Workflow, type WorkflowRun } from "@/lib/api";
import { useSession } from "@/lib/session";
import { runInput, type InputField } from "@/lib/workflow";
import { useWorkflowVersion } from "@/lib/workflow-queries";

export function RunPanel({
  workflow,
  dirty,
  run,
  onStart,
}: {
  workflow: Workflow;
  dirty: boolean;
  run: WorkflowRun | undefined;
  onStart: (runId: string) => void;
}) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const id = useId();
  const [values, setValues] = useState<Record<string, string>>({});
  const version = useWorkflowVersion(workflow.latest_version_id);
  const start = useMutation({
    mutationFn: (fields: InputField[]) =>
      api.post<WorkflowRun>("/workflow-runs", {
        workflow_id: workflow.id,
        workflow_version_id: workflow.latest_version_id,
        input: runInput(fields, values),
      }),
    onSuccess: (started) => {
      queryClient.setQueryData(["workflow-runs", started.id], started);
      void queryClient.invalidateQueries({ queryKey: ["workflow-runs", "list"] });
      onStart(started.id);
    },
  });
  if (!can("agents:run"))
    return <p className="text-sm text-muted-foreground">Your role cannot run workflows.</p>;
  if (!version.data) return <ListSkeleton rows={2} />;
  const fields = version.data.definition.nodes.flatMap((node) =>
    node.type === "start" ? node.config.inputs : [],
  );
  const missing = fields.some(
    (field) => field.required && field.type !== "boolean" && !values[field.name],
  );
  const active = run !== undefined && run.finished_at === null;
  return (
    <>
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          start.mutate(fields);
        }}
      >
        <FieldGroup className="gap-4">
          {fields.map((field) => {
            const fieldId = `${id}-${field.name}`;
            const value = values[field.name] ?? "";
            const set = (next: string) => setValues({ ...values, [field.name]: next });
            if (field.type === "boolean")
              return (
                <Label key={field.name}>
                  <Checkbox
                    checked={value === "true"}
                    onCheckedChange={(checked) => set(String(checked))}
                  />
                  {field.name}
                </Label>
              );
            return (
              <Field key={field.name}>
                <FieldLabel htmlFor={fieldId}>
                  {field.name}
                  {!field.required && " (optional)"}
                </FieldLabel>
                {field.type === "number" ? (
                  <Input
                    id={fieldId}
                    type="number"
                    step="any"
                    value={value}
                    onChange={(event) => set(event.target.value)}
                  />
                ) : (
                  <Textarea
                    id={fieldId}
                    className="min-h-16"
                    value={value}
                    onChange={(event) => set(event.target.value)}
                  />
                )}
              </Field>
            );
          })}
        </FieldGroup>
        {fields.length === 0 && (
          <p className="text-sm text-muted-foreground">This workflow needs no input.</p>
        )}
        <Button type="submit" disabled={missing || active || start.isPending}>
          <Play aria-hidden /> Run v{workflow.latest_version}
        </Button>
        {dirty && (
          <p className="text-sm text-warning">
            Your unsaved changes are not part of this run. Save them first to try them.
          </p>
        )}
        {start.error && <FieldError>{errorMessage(start.error)}</FieldError>}
      </form>
      {run && (
        <section aria-label="Latest run" className="space-y-4 border-t pt-4">
          <div className="flex flex-wrap items-center gap-2" aria-live="polite">
            <StatusLabel status={run.status} />
            {run.is_mock && <MockBadge />}
            <Link
              href={`/workflows/runs/${run.id}`}
              className="ml-auto text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
            >
              Run details
            </Link>
          </div>
          <RunResult run={run} />
          <div className="flex gap-2">
            <RunActions run={run} />
          </div>
        </section>
      )}
    </>
  );
}
