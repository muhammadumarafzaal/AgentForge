"use client";

import { Plus, X } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Controller, useWatch, type UseFormReturn } from "react-hook-form";

import { AttachedMcpTools } from "@/components/mcp/attached-tools";
import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field";
import { modelOptions, type ConfigForm } from "@/lib/agent-form";
import { useModels, useProviderKinds, useProviders, useTools } from "@/lib/queries";

/** Which optional settings the chosen primary model's provider accepts. */
export function useModelSupport(primary: string) {
  const providers = useProviders();
  const kinds = useProviderKinds();
  const provider = providers.data?.find((p) => primary.startsWith(p.id));
  const kind = kinds.data?.find((k) => k.kind === provider?.kind);
  return {
    // Saving earlier would drop settings the provider does accept.
    ready: providers.isSuccess && kinds.isSuccess,
    temperature: kind?.temperature ?? false,
    effort: kind?.effort ?? false,
  };
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <fieldset className="grid gap-x-8 gap-y-4 border-t pt-6 first:border-t-0 first:pt-0 lg:grid-cols-[10rem_1fr]">
      <legend className="sr-only">{title}</legend>
      <h2 aria-hidden className="font-medium">
        {title}
      </h2>
      <FieldGroup className="max-w-2xl">{children}</FieldGroup>
    </fieldset>
  );
}

export function ConfigFields<T extends ConfigForm>({
  form: typedForm,
  projectId,
  children,
}: {
  projectId: string;
  form: UseFormReturn<T, unknown, T>;
  /** More sections, shown before the limits. */
  children?: ReactNode;
}) {
  // Callers may add fields of their own; this component only touches the configuration.
  const form = typedForm as unknown as UseFormReturn<ConfigForm, unknown, ConfigForm>;
  const models = useModels();
  const providers = useProviders();
  const tools = useTools();
  const [primary, fallbacks] = useWatch({ control: form.control, name: ["primary", "fallbacks"] });
  const supports = useModelSupport(primary);
  const enabled = providers.data?.filter((p) => p.enabled) ?? [];
  const names = new Map(enabled.map((p) => [p.id, p.name]));
  const options = modelOptions(
    models.data?.filter((m) => names.has(m.provider_id)) ?? [],
    names,
  );
  const hasNoModels = models.isSuccess && providers.isSuccess && options.length === 0;

  return (
    <div className="space-y-8">
      <Section title="Instructions">
        <TextField
          form={form}
          name="system_prompt"
          label="System prompt"
          multiline
          className="min-h-40 font-mono text-[13px] leading-relaxed"
          placeholder="You are a support agent for…"
        />
      </Section>

      <Section title="Model">
        <Controller
          control={form.control}
          name="primary"
          render={({ field, fieldState }) => (
            <Field data-invalid={fieldState.invalid}>
              <FieldLabel htmlFor="primary">Model</FieldLabel>
              <Picker
                id="primary"
                value={field.value || null}
                onChange={field.onChange}
                options={options}
                placeholder="Choose a model"
                aria-invalid={fieldState.invalid}
              />
              {hasNoModels && (
                <FieldDescription>
                  No models are available. <Link href="/integrations">Connect a provider</Link>{" "}
                  first.
                </FieldDescription>
              )}
              <FieldError errors={[fieldState.error]} />
            </Field>
          )}
        />
        <Controller
          control={form.control}
          name="fallbacks"
          render={({ field }) => (
            <Field>
              <FieldLabel>Fallback models</FieldLabel>
              <FieldDescription>
                Tried in order when the model above keeps failing.
              </FieldDescription>
              {field.value.map((value, index) => (
                <div key={index} className="flex gap-2">
                  <Picker
                    aria-label={`Fallback ${index + 1}`}
                    value={value || null}
                    onChange={(next) =>
                      field.onChange(field.value.map((v, i) => (i === index ? next : v)))
                    }
                    options={options}
                    placeholder="Choose a model"
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Remove fallback ${index + 1}`}
                    onClick={() => field.onChange(field.value.filter((_, i) => i !== index))}
                  >
                    <X />
                  </Button>
                </div>
              ))}
              <FieldError
                errors={
                  form.formState.errors.fallbacks
                    ? [{ message: "Choose a model for each fallback, or remove it." }]
                    : []
                }
              />
              {field.value.length < 3 && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="w-fit"
                  onClick={() => field.onChange([...field.value, ""])}
                >
                  <Plus aria-hidden /> Add fallback
                </Button>
              )}
            </Field>
          )}
        />
        {fallbacks.length > 0 && (
          <Controller
            control={form.control}
            name="routing"
            render={({ field }) => (
              <Field>
                <FieldLabel htmlFor="routing">Order</FieldLabel>
                <Picker
                  id="routing"
                  value={field.value}
                  onChange={field.onChange}
                  options={[
                    { value: "priority", label: "As listed" },
                    { value: "lowest_cost", label: "Cheapest first, by catalog price" },
                  ]}
                />
              </Field>
            )}
          />
        )}
        <div className="grid gap-5 sm:grid-cols-2">
          <TextField form={form} name="max_output_tokens" label="Max output tokens" numeric />
          {supports.temperature && (
            <TextField
              form={form}
              name="temperature"
              label="Temperature"
              numeric
              placeholder="Provider default"
            />
          )}
          {supports.effort && (
            <Controller
              control={form.control}
              name="effort"
              render={({ field }) => (
                <Field>
                  <FieldLabel htmlFor="effort">Effort</FieldLabel>
                  <Picker
                    id="effort"
                    value={field.value}
                    onChange={field.onChange}
                    options={[
                      { value: "default", label: "Provider default" },
                      { value: "low", label: "Low" },
                      { value: "medium", label: "Medium" },
                      { value: "high", label: "High" },
                      { value: "xhigh", label: "Extra high" },
                      { value: "max", label: "Maximum" },
                    ]}
                  />
                </Field>
              )}
            />
          )}
        </div>
      </Section>

      <Section title="Tools">
        <Controller
          control={form.control}
          name="tools"
          render={({ field }) => (
            <div className="space-y-4">
              {tools.data?.map((tool) => (
                <Field key={tool.name} orientation="horizontal">
                  <Checkbox
                    id={`tool-${tool.name}`}
                    checked={field.value.includes(tool.name)}
                    onCheckedChange={(checked) =>
                      field.onChange(
                        checked
                          ? [...field.value, tool.name]
                          : field.value.filter((name) => name !== tool.name),
                      )
                    }
                  />
                  <FieldContent>
                    <FieldLabel htmlFor={`tool-${tool.name}`} className="font-mono">
                      {tool.name}
                    </FieldLabel>
                    <FieldDescription>{tool.description}</FieldDescription>
                  </FieldContent>
                </Field>
              ))}
            </div>
          )}
        />
        <Controller
          control={form.control}
          name="mcp_tools"
          render={({ field, fieldState }) => (
            <AttachedMcpTools
              projectId={projectId}
              value={field.value}
              error={fieldState.error?.message}
              onChange={field.onChange}
            />
          )}
        />
      </Section>

      <Section title="Output">
        <TextField
          form={form}
          name="output_schema"
          label="Output schema"
          multiline
          spellCheck={false}
          className="min-h-32 font-mono text-[13px] leading-relaxed"
          placeholder='{"type": "object", "properties": {…}}'
          description="Optional JSON Schema for the final answer. An answer that does not match is retried, and the text appears once it is complete."
        />
      </Section>

      {children}

      <Section title="Limits">
        <div className="grid gap-5 sm:grid-cols-2">
          <TextField
            form={form}
            name="max_iterations"
            label="Max steps"
            numeric
            description="Model calls in one run."
          />
          <TextField
            form={form}
            name="max_total_tokens"
            label="Max total tokens"
            numeric
            description="No new step starts past this."
          />
          <TextField form={form} name="timeout_seconds" label="Time limit (seconds)" numeric />
          <TextField
            form={form}
            name="max_attempts"
            label="Attempts per model call"
            numeric
            description="Covers rate limits and outages."
          />
          <TextField
            form={form}
            name="backoff_seconds"
            label="First retry delay (seconds)"
            numeric
            description="Doubles after each attempt."
          />
        </div>
      </Section>
    </div>
  );
}
