"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Label } from "@/components/ui/label";
import { api, type Run } from "@/lib/api";
import { LIST_LIMIT, useDatasets, type DatasetVersion } from "@/lib/evaluation";

const schema = z.object({
  dataset_id: z.string().min(1, "Choose a dataset."),
  expected_output: z.string().max(100_000),
  include_tools: z.boolean(),
});
type Values = z.infer<typeof schema>;

function AddDialog({ run, onClose }: { run: Run; onClose: () => void }) {
  const queryClient = useQueryClient();
  const datasets = useDatasets(`project_id=${run.project_id}&limit=${LIST_LIMIT}`);
  const form = useForm<Values, unknown, Values>({
    resolver: zodResolver(schema),
    defaultValues: { dataset_id: "", expected_output: run.output ?? "", include_tools: false },
  });
  const add = useMutation({
    mutationFn: ({ dataset_id, expected_output, include_tools }: Values) =>
      api.post<{ version: DatasetVersion; left_out_private: boolean }>(
        `/datasets/${dataset_id}/examples`,
        {
          run_id: run.id,
          include_output: expected_output !== "",
          include_tools,
          // The server decides whether the agent's own answer may be copied.
          expected_output:
            expected_output === "" || expected_output === run.output ? null : expected_output,
        },
      ),
    onSuccess: async ({ version, left_out_private }) => {
      await queryClient.invalidateQueries({ queryKey: ["datasets"] });
      toast.success(
        left_out_private
          ? "Added the input only. The answer uses documents or memory that others may not read."
          : `Added to version ${version.number}`,
      );
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Add to a dataset"
      description="The input of this run becomes an example."
      submitLabel="Add example"
      pending={add.isPending}
      error={add.error ?? datasets.error}
      onSubmit={form.handleSubmit((values) => add.mutate(values))}
    >
      <Controller
        control={form.control}
        name="dataset_id"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <FieldLabel htmlFor="add-dataset">Dataset</FieldLabel>
            <Picker
              id="add-dataset"
              value={field.value || null}
              onChange={field.onChange}
              aria-invalid={fieldState.invalid}
              placeholder="Choose a dataset"
              options={(datasets.data?.items ?? []).map((d) => ({ value: d.id, label: d.name }))}
            />
            {datasets.data?.items.length === 0 && (
              <FieldDescription>
                This project has no datasets.{" "}
                <Link href="/evaluation?tab=datasets">Create one</Link> first.
              </FieldDescription>
            )}
            <FieldError errors={[fieldState.error]} />
          </Field>
        )}
      />
      <TextField
        form={form}
        name="expected_output"
        label="Expected answer"
        multiline
        description="This is what the agent said. Correct it if it is not right, or leave it empty."
      />
      {run.tool_executions.length > 0 && (
        <Controller
          control={form.control}
          name="include_tools"
          render={({ field }) => (
            <Label className="font-normal">
              <Checkbox checked={field.value} onCheckedChange={(on) => field.onChange(on)} />
              Expect the same tool calls
            </Label>
          )}
        />
      )}
    </FormDialog>
  );
}

export function AddToDataset({ run }: { run: Run }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)}>
        Add to dataset
      </Button>
      {open && <AddDialog run={run} onClose={() => setOpen(false)} />}
    </>
  );
}
