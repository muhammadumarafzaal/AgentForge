"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Controller,
  useFieldArray,
  useForm,
  useWatch,
  type Control,
  type UseFormReturn,
} from "react-hook-form";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldLabel,
  FieldLegend,
  FieldSet,
} from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, type Agent, type Page } from "@/lib/api";
import { LIST_LIMIT as VERSION_LIMIT, useVersions } from "@/lib/deployments";
import {
  LIST_LIMIT,
  metricName,
  RUN_METRICS,
  toThresholdValue,
  UNIT_LABEL,
  useDatasets,
  useEvaluators,
  type Experiment,
  type Metric,
} from "@/lib/evaluation";
import { formatNumber } from "@/lib/format";

const MAX_AGENTS = 5;

const schema = z.object({
  name: z.string().trim().min(1, "Enter a name.").max(120),
  dataset_id: z.string().min(1, "Choose a dataset."),
  agents: z
    .array(z.object({ agent_id: z.string(), version_id: z.string().min(1, "Choose an agent.") }))
    .min(1)
    .refine((agents) => new Set(agents.map((a) => a.version_id)).size === agents.length, {
      error: "Choose each version only once.",
      // Only then are the single rows complete.
      when: ({ value }) =>
        (value as { version_id: string }[]).every((agent) => agent.version_id !== ""),
    }),
  evaluators: z.array(z.string()).max(10, "Choose at most 10 evaluators."),
  gate: z.array(
    z.object({
      metric: z.string().min(1, "Choose a metric."),
      side: z.enum(["min", "max"]),
      value: z.number("Enter a number.").nullable(),
    }),
  ),
});
type Values = z.infer<typeof schema>;
type Form = UseFormReturn<Values, unknown, Values>;

function VersionPicker({ control, index }: { control: Control<Values, unknown, Values>; index: number }) {
  const agentId = useWatch({ control, name: `agents.${index}.agent_id` });
  const versions = useVersions(agentId ? { kind: "agent", id: agentId } : null);
  return (
    <Controller
      control={control}
      name={`agents.${index}.version_id`}
      render={({ field }) => (
        <Picker
          aria-label={`Version ${index + 1}`}
          className="w-28 shrink-0"
          value={field.value || null}
          onChange={field.onChange}
          disabled={!agentId}
          placeholder="Version"
          options={(versions.data?.items ?? []).map((v) => ({
            value: v.id,
            label: `v${v.number}`,
          }))}
        />
      )}
    />
  );
}

function AgentRows({ form, projectId }: { form: Form; projectId: string | undefined }) {
  const rows = useFieldArray({ control: form.control, name: "agents" });
  const agents = useQuery({
    queryKey: ["agents", "list", "project", projectId],
    queryFn: () =>
      api.get<Page<Agent>>(`/agents?project_id=${projectId}&limit=${VERSION_LIMIT}`),
    enabled: projectId !== undefined,
  });
  const items = agents.data?.items ?? [];
  const errors = form.formState.errors.agents;
  return (
    <FieldSet>
      <FieldLegend variant="label">Agent versions</FieldLegend>
      {rows.fields.map((row, index) => (
        <div key={row.id}>
          <div className="flex gap-2">
            <Controller
              control={form.control}
              name={`agents.${index}.agent_id`}
              render={({ field }) => (
                <Picker
                  aria-label={`Agent ${index + 1}`}
                  className="min-w-0 flex-1"
                  value={field.value || null}
                  disabled={!projectId}
                  placeholder={
                    !projectId
                      ? "Choose a dataset first"
                      : agents.isSuccess && items.length === 0
                        ? "No agents in this project"
                        : "Choose an agent"
                  }
                  onChange={(id) => {
                    field.onChange(id);
                    const latest = items.find((agent) => agent.id === id)?.latest_version_id ?? "";
                    form.setValue(`agents.${index}.version_id`, latest, {
                      shouldValidate: form.formState.isSubmitted,
                    });
                  }}
                  options={items.map((agent) => ({ value: agent.id, label: agent.name }))}
                />
              )}
            />
            <VersionPicker control={form.control} index={index} />
            {rows.fields.length > 1 && (
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Remove agent ${index + 1}`}
                onClick={() => rows.remove(index)}
              >
                <X />
              </Button>
            )}
          </div>
          <FieldError errors={[errors?.[index]?.version_id]} />
        </div>
      ))}
      <FieldError errors={[errors?.root]} />
      {rows.fields.length < MAX_AGENTS && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="w-fit"
          onClick={() => rows.append({ agent_id: "", version_id: "" })}
        >
          <Plus aria-hidden /> Add another version to compare
        </Button>
      )}
    </FieldSet>
  );
}

function GateRows({ form, metrics }: { form: Form; metrics: Metric[] }) {
  const rows = useFieldArray({ control: form.control, name: "gate" });
  const gate = useWatch({ control: form.control, name: "gate" });
  return (
    <FieldSet>
      <FieldLegend variant="label">Limits (optional)</FieldLegend>
      <FieldDescription>
        The experiment passes when every agent version keeps every limit on average. An example
        without a value counts against it.
      </FieldDescription>
      {rows.fields.map((row, index) => {
        const metric = metrics.find((m) => m.key === gate[index]?.metric);
        const error = form.formState.errors.gate?.[index];
        return (
          <div key={row.id} className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <Controller
                control={form.control}
                name={`gate.${index}.metric`}
                render={({ field }) => (
                  <Picker
                    aria-label={`Metric of limit ${index + 1}`}
                    className="min-w-40 flex-1"
                    value={metric ? field.value : null}
                    onChange={(key) => {
                      field.onChange(key);
                      const chosen = metrics.find((m) => m.key === key);
                      form.setValue(
                        `gate.${index}.side`,
                        chosen?.higher_is_better === false ? "max" : "min",
                      );
                    }}
                    placeholder="Metric"
                    options={metrics.map((m) => ({ value: m.key, label: metricName(m) }))}
                  />
                )}
              />
              <Controller
                control={form.control}
                name={`gate.${index}.side`}
                render={({ field }) => (
                  <Picker
                    aria-label={`Kind of limit ${index + 1}`}
                    className="w-28"
                    value={field.value}
                    onChange={field.onChange}
                    options={[
                      { value: "min", label: "at least" },
                      { value: "max", label: "at most" },
                    ]}
                  />
                )}
              />
              <Input
                aria-label={`Value of limit ${index + 1}`}
                type="number"
                step="any"
                inputMode="decimal"
                className="w-24"
                {...form.register(`gate.${index}.value`, {
                  setValueAs: (value) => (value === "" || value === null ? null : Number(value)),
                })}
              />
              <span className="w-12 text-sm text-muted-foreground">
                {metric && UNIT_LABEL[metric.unit]}
              </span>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Remove limit ${index + 1}`}
                onClick={() => rows.remove(index)}
              >
                <X />
              </Button>
            </div>
            <FieldError errors={[error?.metric, error?.value]} />
          </div>
        );
      })}
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="w-fit"
        onClick={() => rows.append({ metric: "", side: "min", value: null })}
      >
        <Plus aria-hidden /> Add limit
      </Button>
    </FieldSet>
  );
}

export function CreateExperiment({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const datasets = useDatasets(`limit=${LIST_LIMIT}`);
  const form: Form = useForm<Values, unknown, Values>({
    resolver: zodResolver(schema),
    defaultValues: {
      name: "",
      dataset_id: "",
      agents: [{ agent_id: "", version_id: "" }],
      evaluators: [],
      gate: [],
    },
  });
  const [datasetId, chosen, agents] = useWatch({
    control: form.control,
    name: ["dataset_id", "evaluators", "agents"],
  });
  const dataset = datasets.data?.items.find((d) => d.id === datasetId);
  const evaluators = useEvaluators(
    `project_id=${dataset?.project_id}&limit=${LIST_LIMIT}`,
    dataset !== undefined,
  );
  const available = dataset ? (evaluators.data?.items ?? []) : [];
  const metrics = [
    ...RUN_METRICS,
    ...available
      .filter((e) => chosen.includes(e.latest_version.id))
      .flatMap((e) => e.latest_version.metrics),
  ];
  const start = useMutation({
    mutationFn: (values: Values) =>
      api.post<Experiment>("/experiments", {
        name: values.name,
        dataset_version_id: dataset!.latest_version.id,
        agent_version_ids: values.agents.map((agent) => agent.version_id),
        evaluator_version_ids: values.evaluators,
        gate: values.gate.map(({ metric: key, side, value }) => {
          const metric = metrics.find((m) => m.key === key)!;
          return {
            evaluator_version_id: metric.evaluator_version_id ?? null,
            metric: metric.metric,
            [side]: toThresholdValue(metric.unit, value!),
          };
        }),
      }),
    onSuccess: async (experiment) => {
      await queryClient.invalidateQueries({ queryKey: ["experiments", "list"] });
      router.push(`/evaluation/experiments/${experiment.id}`);
    },
  });

  function submit(values: Values) {
    let valid = true;
    values.gate.forEach(({ metric, value }, index) => {
      if (value === null) {
        form.setError(`gate.${index}.value`, { message: "Enter a number." });
        valid = false;
      }
      if (!metrics.some((m) => m.key === metric)) {
        form.setError(`gate.${index}.metric`, { message: "Choose a metric that is measured." });
        valid = false;
      }
    });
    if (valid) start.mutate(values);
  }

  const runs = (dataset?.latest_version.example_count ?? 0) * agents.length;
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Start an experiment"
      submitLabel="Start experiment"
      className="sm:max-w-xl"
      pending={start.isPending || start.isSuccess}
      error={start.error ?? datasets.error ?? evaluators.error}
      onSubmit={form.handleSubmit(submit)}
    >
      <TextField form={form} name="name" label="Name" placeholder="New prompt" autoFocus />
      <Controller
        control={form.control}
        name="dataset_id"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <FieldLabel htmlFor="experiment-dataset">Dataset</FieldLabel>
            <Picker
              id="experiment-dataset"
              value={field.value || null}
              aria-invalid={fieldState.invalid}
              placeholder="Choose a dataset"
              onChange={(id) => {
                const next = datasets.data?.items.find((d) => d.id === id);
                field.onChange(id);
                // Agents and evaluators belong to a project.
                if (next?.project_id !== dataset?.project_id) {
                  form.setValue("agents", [{ agent_id: "", version_id: "" }]);
                  form.setValue("evaluators", []);
                  form.setValue("gate", []);
                }
              }}
              options={(datasets.data?.items ?? []).map((d) => ({
                value: d.id,
                label: `${d.name} v${d.latest_version.number} · ${formatNumber(d.latest_version.example_count)} ${d.latest_version.example_count === 1 ? "example" : "examples"}`,
              }))}
            />
            {datasets.data?.items.length === 0 && (
              <FieldDescription>
                You have no datasets. <Link href="/evaluation?tab=datasets">Create one</Link> first.
              </FieldDescription>
            )}
            <FieldError errors={[fieldState.error]} />
          </Field>
        )}
      />
      <AgentRows form={form} projectId={dataset?.project_id} />
      <Controller
        control={form.control}
        name="evaluators"
        render={({ field, fieldState }) => (
          <FieldSet>
            <FieldLegend variant="label">Evaluators</FieldLegend>
            <FieldDescription>
              Latency, tokens and cost are always measured.
              {dataset && evaluators.isSuccess && available.length === 0 && (
                <>
                  {" "}
                  This project has no evaluators.{" "}
                  <Link href="/evaluation?tab=evaluators">Create one</Link> to measure quality.
                </>
              )}
            </FieldDescription>
            {available.map((evaluator) => {
              const id = evaluator.latest_version.id;
              return (
                <Label key={id} className="font-normal">
                  <Checkbox
                    checked={field.value.includes(id)}
                    onCheckedChange={(on) =>
                      field.onChange(on ? [...field.value, id] : field.value.filter((v) => v !== id))
                    }
                  />
                  {evaluator.name}
                </Label>
              );
            })}
            <FieldError errors={[fieldState.error]} />
          </FieldSet>
        )}
      />
      <GateRows form={form} metrics={metrics} />
      <p className="rounded-lg border border-warning/40 p-3 text-sm">
        {runs > 0 && `This starts ${formatNumber(runs)} agent ${runs === 1 ? "run" : "runs"}. `}
        The runs are real: tools take effect, and models cost what they always cost. An agent that
        asks for an approval is stopped.
      </p>
    </FormDialog>
  );
}
