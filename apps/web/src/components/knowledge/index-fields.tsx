"use client";

import Link from "next/link";
import { Controller, useWatch, type FieldValues, type UseFormReturn } from "react-hook-form";

import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import type { Provider } from "@/lib/api";
import { useEmbeddingModels, type EmbeddingModel, type IndexForm } from "@/lib/knowledge";
import { useProviderKinds, useProviders } from "@/lib/queries";

export const defaultIndex: IndexForm = {
  provider_id: "",
  model: "",
  dimensions: 0,
  chunk_size: 400,
  chunk_overlap: 60,
};

/** The connected providers that can turn text into vectors. */
export function useEmbeddingProviders() {
  const providers = useProviders();
  const kinds = useProviderKinds();
  const supported = new Set(kinds.data?.filter((k) => k.embeddings).map((k) => k.kind));
  return {
    ready: providers.isSuccess && kinds.isSuccess,
    error: providers.error ?? kinds.error,
    items: providers.data?.filter((p) => p.enabled && supported.has(p.kind)) ?? [],
  };
}

export function suggestedModel(provider: Provider | undefined, models: EmbeddingModel[] = []) {
  const model = models.find((m) => m.kind === provider?.kind);
  return { model: model?.model ?? "", dimensions: model?.dimensions ?? 0 };
}

/** The model that makes documents searchable, and how they are cut into passages. */
export function IndexFields<T extends FieldValues & IndexForm>({
  form: typedForm,
}: {
  form: UseFormReturn<T, unknown, T>;
}) {
  const form = typedForm as unknown as UseFormReturn<IndexForm, unknown, IndexForm>;
  const providers = useEmbeddingProviders();
  const models = useEmbeddingModels();
  const providerId = useWatch({ control: form.control, name: "provider_id" });
  const provider = providers.items.find((p) => p.id === providerId);
  const suggestions = models.data?.filter((m) => m.kind === provider?.kind) ?? [];
  return (
    <>
      <Controller
        control={form.control}
        name="provider_id"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <FieldLabel htmlFor="embedding-provider">Embedding provider</FieldLabel>
            <Picker
              id="embedding-provider"
              value={field.value || null}
              onChange={(id) => {
                field.onChange(id);
                const next = suggestedModel(
                  providers.items.find((p) => p.id === id),
                  models.data,
                );
                form.setValue("model", next.model);
                form.setValue("dimensions", next.dimensions);
              }}
              options={providers.items.map((p) => ({ value: p.id, label: p.name }))}
              placeholder="Choose a provider"
              aria-invalid={fieldState.invalid}
            />
            <FieldDescription>
              {providers.ready && providers.items.length === 0 ? (
                <>
                  No connected provider has an embeddings API.{" "}
                  <Link href="/integrations">Connect one</Link> first. Anthropic does not offer
                  embeddings.
                </>
              ) : provider?.kind === "mock" ? (
                "The mock calls no model. It finds shared words, not shared meaning."
              ) : (
                "Document text is sent to this provider. Anthropic does not offer embeddings."
              )}
            </FieldDescription>
            <FieldError errors={[fieldState.error]} />
          </Field>
        )}
      />
      <div className="grid gap-5 sm:grid-cols-2">
        <TextField
          form={form}
          name="model"
          label="Embedding model"
          list="embedding-models"
          autoComplete="off"
        />
        <datalist id="embedding-models">
          {suggestions.map((m) => (
            <option key={m.model} value={m.model} />
          ))}
        </datalist>
        <TextField form={form} name="dimensions" label="Dimensions" numeric />
        <TextField
          form={form}
          name="chunk_size"
          label="Passage size (tokens)"
          numeric
          description="Estimated from the text length."
        />
        <TextField form={form} name="chunk_overlap" label="Overlap (tokens)" numeric />
      </div>
    </>
  );
}
