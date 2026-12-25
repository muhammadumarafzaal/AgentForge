"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import type { ReactNode } from "react";
import { Controller, useForm, useWatch, type UseFormReturn } from "react-hook-form";

import { ProjectField, useDefaultProject } from "@/components/evaluation/project-field";
import { FormDialog } from "@/components/form-dialog";
import { suggestedModel, useEmbeddingProviders } from "@/components/knowledge/index-fields";
import { Picker, type Option } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Label } from "@/components/ui/label";
import { modelOptions, parseRef } from "@/lib/agent-form";
import { api } from "@/lib/api";
import type { Evaluator } from "@/lib/evaluation";
import {
  emptyEvaluator,
  EVALUATOR_TYPES,
  evaluatorSchema,
  toEvaluatorConfig,
  toEvaluatorForm,
  type EvaluatorForm,
} from "@/lib/evaluator-form";
import { useEmbeddingModels } from "@/lib/knowledge";
import { useModels, useProviders } from "@/lib/queries";

type Form = UseFormReturn<EvaluatorForm, unknown, EvaluatorForm>;
type PickerName = "type" | "match" | "mode" | "criterion" | "provider_id" | "judge";
type FlagName = "ignore_case" | "ignore_whitespace" | "ignore_punctuation" | "allow_extra";

function PickerField({
  form,
  name,
  label,
  options,
  placeholder,
  description,
  disabled,
  onPick,
}: {
  form: Form;
  name: PickerName;
  label: string;
  options: Option[];
  placeholder?: string;
  description?: ReactNode;
  disabled?: boolean;
  onPick?: (value: string) => void;
}) {
  const id = `evaluator-${name}`;
  return (
    <Controller
      control={form.control}
      name={name}
      render={({ field, fieldState }) => (
        <Field data-invalid={fieldState.invalid}>
          <FieldLabel htmlFor={id}>{label}</FieldLabel>
          <Picker
            id={id}
            value={field.value || null}
            onChange={(value) => {
              field.onChange(value);
              onPick?.(value);
            }}
            options={options}
            placeholder={placeholder}
            disabled={disabled}
            aria-invalid={fieldState.invalid}
          />
          {description && <FieldDescription>{description}</FieldDescription>}
          <FieldError errors={[fieldState.error]} />
        </Field>
      )}
    />
  );
}

function Flag({ form, name, label }: { form: Form; name: FlagName; label: string }) {
  return (
    <Controller
      control={form.control}
      name={name}
      render={({ field }) => (
        <Label className="font-normal">
          <Checkbox checked={field.value} onCheckedChange={(on) => field.onChange(on)} />
          {label}
        </Label>
      )}
    />
  );
}

function SimilarityFields({ form }: { form: Form }) {
  const providers = useEmbeddingProviders();
  const models = useEmbeddingModels();
  return (
    <>
      <PickerField
        form={form}
        name="provider_id"
        label="Embedding provider"
        placeholder="Choose a provider"
        options={providers.items.map((p) => ({ value: p.id, label: p.name }))}
        onPick={(id) => {
          const next = suggestedModel(
            providers.items.find((p) => p.id === id),
            models.data,
          );
          form.setValue("model", next.model);
          form.setValue("dimensions", next.dimensions);
        }}
        description={
          providers.ready && providers.items.length === 0 ? (
            <>
              No connected provider has an embeddings API.{" "}
              <Link href="/integrations">Connect one</Link> first.
            </>
          ) : (
            "Answers and expected answers are sent to this provider."
          )
        }
      />
      <div className="grid gap-5 sm:grid-cols-2">
        <TextField form={form} name="model" label="Embedding model" autoComplete="off" />
        <TextField form={form} name="dimensions" label="Dimensions" numeric />
      </div>
    </>
  );
}

function JudgeFields({ form }: { form: Form }) {
  const models = useModels();
  const providers = useProviders();
  const criterion = useWatch({ control: form.control, name: "criterion" });
  const judge = useWatch({ control: form.control, name: "judge" });
  const enabled = providers.data?.filter((p) => p.enabled) ?? [];
  const names = new Map(enabled.map((p) => [p.id, p.name]));
  const options = modelOptions(
    models.data?.filter((m) => names.has(m.provider_id)) ?? [],
    names,
  );
  const isMock =
    judge !== "" && enabled.find((p) => p.id === parseRef(judge).provider_id)?.kind === "mock";
  return (
    <>
      <PickerField
        form={form}
        name="criterion"
        label="Criterion"
        options={[
          { value: "answer_relevance", label: "Answer relevance" },
          { value: "faithfulness", label: "Faithfulness" },
          { value: "custom", label: "Your own" },
        ]}
        description={
          {
            answer_relevance: "Whether the answer addresses the question.",
            faithfulness:
              "Whether what the tools returned supports the answer. Skipped when no tool was used.",
            custom: "Rated by the rubric below.",
          }[criterion]
        }
      />
      {criterion === "custom" && (
        <TextField
          form={form}
          name="rubric"
          label="Rubric"
          multiline
          placeholder="5: polite and precise. 3: precise but curt. 1: rude or vague."
          description="Say what earns 5 and what earns 1."
        />
      )}
      <PickerField
        form={form}
        name="judge"
        label="Model"
        placeholder="Choose a model"
        options={options}
        description={
          models.isSuccess && providers.isSuccess && options.length === 0 ? (
            <>
              No models are available. <Link href="/integrations">Connect a provider</Link> first.
            </>
          ) : isMock ? (
            "The mock calls no model. It gives every answer a 3, only to try things out."
          ) : (
            "Questions and answers are sent to this model. A model tends to rate its own answers too well, so choose another one than the agent uses."
          )
        }
      />
    </>
  );
}

function TypeFields({ form, type }: { form: Form; type: EvaluatorForm["type"] }) {
  switch (type) {
    case "exact_match":
      return (
        <>
          <Flag form={form} name="ignore_case" label="Ignore upper and lower case" />
          <Flag form={form} name="ignore_whitespace" label="Ignore extra spaces and line breaks" />
          <Flag form={form} name="ignore_punctuation" label="Ignore punctuation" />
        </>
      );
    case "contains":
      return (
        <>
          <TextField
            form={form}
            name="values"
            label="Text to look for"
            multiline
            description="One per line. Leave empty to look for the expected answer of each example."
          />
          <PickerField
            form={form}
            name="match"
            label="The answer has to contain"
            options={[
              { value: "all", label: "All of them" },
              { value: "any", label: "At least one" },
            ]}
          />
          <Flag form={form} name="ignore_case" label="Ignore upper and lower case" />
        </>
      );
    case "json_schema":
      return (
        <TextField
          form={form}
          name="output_schema"
          label="JSON Schema"
          multiline
          spellCheck={false}
          className="min-h-40 font-mono text-[13px]"
        />
      );
    case "tool_selection":
      return null;
    case "tool_arguments":
      return <Flag form={form} name="allow_extra" label="Accept calls with further arguments" />;
    case "trajectory":
      return (
        <PickerField
          form={form}
          name="mode"
          label="How strictly"
          options={[
            { value: "strict", label: "Same tools in the same order" },
            { value: "unordered", label: "Same tools in any order" },
            { value: "subset", label: "No unexpected tool" },
          ]}
        />
      );
    case "retrieval":
      return (
        <TextField
          form={form}
          name="k"
          label="Documents that count"
          numeric
          description="Only the first ones that the agent found are looked at."
        />
      );
    case "semantic_similarity":
      return <SimilarityFields form={form} />;
    case "judge":
      return <JudgeFields form={form} />;
  }
}

/** Create an evaluator, or save changes to one. New settings become a new version. */
export function EvaluatorDialog({
  evaluator,
  projectId,
  onClose,
}: {
  evaluator?: Evaluator;
  projectId?: string;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const defaultProject = useDefaultProject(projectId);
  const form = useForm<EvaluatorForm, unknown, EvaluatorForm>({
    resolver: zodResolver(evaluatorSchema),
    values: evaluator
      ? toEvaluatorForm(evaluator)
      : { ...emptyEvaluator, project_id: defaultProject },
    resetOptions: { keepDirtyValues: true },
  });
  const type = useWatch({ control: form.control, name: "type" });
  const save = useMutation({
    mutationFn: async (values: EvaluatorForm) => {
      const { project_id, name, description } = values;
      const config = toEvaluatorConfig(values);
      if (!evaluator) {
        await api.post("/evaluators", { project_id, name, description, config });
        return;
      }
      // First what can be repeated: trying again after an error must not add the version twice.
      if (name !== evaluator.name || description !== evaluator.description)
        await api.patch(`/evaluators/${evaluator.id}`, { name, description });
      const before = toEvaluatorConfig(toEvaluatorForm(evaluator));
      if (JSON.stringify(before) !== JSON.stringify(config))
        await api.post(`/evaluators/${evaluator.id}/versions`, { config });
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["evaluators"] });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={evaluator ? "Edit evaluator" : "Create evaluator"}
      description={evaluator && "Experiments that have run keep the settings they used."}
      submitLabel={evaluator ? "Save" : "Create evaluator"}
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <PickerField
        form={form}
        name="type"
        label="What to measure"
        options={EVALUATOR_TYPES}
        disabled={evaluator !== undefined}
        description={EVALUATOR_TYPES.find(({ value }) => value === type)?.description}
        onPick={(value) => {
          if (!form.formState.dirtyFields.name)
            form.setValue("name", EVALUATOR_TYPES.find((t) => t.value === value)!.label);
        }}
      />
      <TextField form={form} name="name" label="Name" />
      <TypeFields form={form} type={type} />
      <TextField form={form} name="description" label="Description (optional)" />
      {!evaluator && <ProjectField form={form} />}
    </FormDialog>
  );
}
