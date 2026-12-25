"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { modelOptions, parseRef, refKey } from "@/lib/agent-form";
import { api } from "@/lib/api";
import type { AssistantStatus } from "@/lib/assistant";
import { useModels, useProviders } from "@/lib/queries";

/** Choose the model that answers for every assistant of the organization. */
export function ModelForm({
  current,
  onClose,
}: {
  current: AssistantStatus["model"];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const providers = useProviders();
  const models = useModels();
  const [value, setValue] = useState(current ? refKey(current) : "");
  const names = new Map(
    providers.data?.filter((p) => p.enabled && p.kind !== "mock").map((p) => [p.id, p.name]),
  );
  const options = modelOptions(models.data?.filter((m) => names.has(m.provider_id)) ?? [], names);
  const save = useMutation({
    mutationFn: () => api.put<AssistantStatus>("/assistant/model", parseRef(value)),
    onSuccess: (status) => {
      queryClient.setQueryData(["assistant", "status"], status);
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Model for the assistants"
      description="All assistants of your organization answer with this model. Its calls count toward your usage and are paid through your own provider."
      submitLabel="Save"
      pending={save.isPending || !options.some((option) => option.value === value)}
      error={save.error ?? providers.error ?? models.error}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <Field>
        <FieldLabel htmlFor="assistant-model">Model</FieldLabel>
        <Picker
          id="assistant-model"
          value={value || null}
          onChange={setValue}
          options={options}
          placeholder={models.data && options.length === 0 ? "No models" : "Select…"}
        />
        <FieldDescription>
          Choose one that can call tools. Models are added under Integrations. The mock provider
          cannot answer.
        </FieldDescription>
      </Field>
    </FormDialog>
  );
}
