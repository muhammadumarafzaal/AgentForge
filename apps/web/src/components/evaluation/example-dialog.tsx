"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";

import { FormDialog } from "@/components/form-dialog";
import { TextField } from "@/components/text-field";
import {
  exampleSchema,
  fromExampleForm,
  toExampleForm,
  type Example,
  type ExampleForm,
} from "@/lib/evaluation";

/** Changes an example in the draft. Nothing is saved until the version is. */
export function ExampleDialog({
  example,
  readOnly,
  onSave,
  onClose,
}: {
  example?: Example;
  readOnly: boolean;
  onSave: (example: Example) => void;
  onClose: () => void;
}) {
  const form = useForm<ExampleForm, unknown, ExampleForm>({
    resolver: zodResolver(exampleSchema),
    defaultValues: toExampleForm(example),
    disabled: readOnly,
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={readOnly ? "Example" : example ? "Edit example" : "Add example"}
      description={
        !readOnly &&
        "Leave out what does not matter. Evaluators skip an example that does not say what they need."
      }
      submitLabel={example ? "Apply" : "Add example"}
      readOnly={readOnly}
      pending={false}
      error={null}
      onSubmit={form.handleSubmit((values) => {
        onSave(fromExampleForm(values));
        onClose();
      })}
    >
      <TextField form={form} name="input" label="Input" multiline autoFocus />
      <TextField form={form} name="expected_output" label="Expected answer" multiline />
      <TextField
        form={form}
        name="expected_sources"
        label="Expected sources"
        multiline
        description="Names of documents that the agent should find, one per line."
      />
      <TextField
        form={form}
        name="expected_tools"
        label="Expected tools"
        multiline
        spellCheck={false}
        className="font-mono text-[13px]"
        placeholder={'[{"name": "search", "arguments": {"q": "refund"}}]'}
        description="Calls in order, as JSON. Leave out the arguments when any are fine. An empty list [] means that no tool should be used."
      />
      <TextField form={form} name="tags" label="Tags" description="Separated by commas." />
      <TextField
        form={form}
        name="metadata"
        label="Metadata"
        multiline
        spellCheck={false}
        className="font-mono text-[13px]"
        description="A JSON object with anything you want to keep."
      />
    </FormDialog>
  );
}
