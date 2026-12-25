"use client";

import { Controller, useWatch, type FieldValues, type UseFormReturn } from "react-hook-form";

import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Field, FieldLabel } from "@/components/ui/field";
import { RETRIEVAL_MODES, type RetrievalForm } from "@/lib/knowledge";

/** How passages are chosen. Used by agents and by the retrieval test. */
export function RetrievalFields<T extends FieldValues & RetrievalForm>({
  form: typedForm,
}: {
  form: UseFormReturn<T, unknown, T>;
}) {
  const form = typedForm as unknown as UseFormReturn<RetrievalForm, unknown, RetrievalForm>;
  const mode = useWatch({ control: form.control, name: "retrieval_mode" });
  return (
    <>
      <div className="grid gap-5 sm:grid-cols-2">
        <Controller
          control={form.control}
          name="retrieval_mode"
          render={({ field }) => (
            <Field>
              <FieldLabel htmlFor="retrieval_mode">Search by</FieldLabel>
              <Picker
                id="retrieval_mode"
                value={field.value}
                onChange={field.onChange}
                options={RETRIEVAL_MODES}
              />
            </Field>
          )}
        />
        <TextField form={form} name="top_k" label="Passages per search" numeric />
        {mode !== "keyword" && (
          <TextField
            form={form}
            name="min_similarity"
            label="Minimum similarity"
            numeric
            placeholder="No minimum"
            description="From -1 to 1. Passages below it are left out."
          />
        )}
      </div>
      <TextField
        form={form}
        name="filter"
        label="Only documents with these attributes"
        multiline
        className="min-h-16 font-mono text-[13px]"
        placeholder="department = finance"
        description="One per line. A document must have all of them. Leave empty to search every document."
      />
    </>
  );
}
