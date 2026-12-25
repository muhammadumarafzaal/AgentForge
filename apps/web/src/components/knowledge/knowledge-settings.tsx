"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmButton } from "@/components/confirm-button";
import { IndexFields } from "@/components/knowledge/index-fields";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { FieldError, FieldGroup } from "@/components/ui/field";
import { api, errorMessage } from "@/lib/api";
import {
  indexSchema,
  toIndexSettings,
  type IndexForm,
  type KnowledgeBase,
} from "@/lib/knowledge";
import { useSession } from "@/lib/session";

function Part({ title, text, children }: { title: string; text?: string; children: ReactNode }) {
  return (
    <section className="grid gap-x-8 gap-y-4 border-t pt-6 first:border-t-0 first:pt-0 lg:grid-cols-[14rem_1fr]">
      <div>
        <h2 className="font-medium">{title}</h2>
        {text && <p className="mt-1 text-sm text-muted-foreground">{text}</p>}
      </div>
      <div className="max-w-2xl">{children}</div>
    </section>
  );
}

const detailsSchema = z.object({
  name: z.string().trim().min(1, "Enter a name.").max(120),
  description: z.string().max(2000),
});

const toIndexForm = (base: KnowledgeBase): IndexForm => ({
  provider_id: base.embedding_provider_id,
  model: base.embedding_model,
  dimensions: base.dimensions,
  chunk_size: base.chunk_size,
  chunk_overlap: base.chunk_overlap,
});

export function KnowledgeSettings({ base }: { base: KnowledgeBase }) {
  const { can } = useSession();
  const readOnly = !can("knowledge:write");
  const router = useRouter();
  const queryClient = useQueryClient();
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
  const details = useForm({
    resolver: zodResolver(detailsSchema),
    defaultValues: { name: base.name, description: base.description },
  });
  const index = useForm<IndexForm, unknown, IndexForm>({
    resolver: zodResolver(indexSchema),
    defaultValues: toIndexForm(base),
  });
  const save = useMutation({
    mutationFn: (values: z.infer<typeof detailsSchema>) =>
      api.patch<KnowledgeBase>(`/knowledge-bases/${base.id}`, values),
    onSuccess: async (saved) => {
      details.reset({ name: saved.name, description: saved.description });
      await refresh();
      toast.success("Saved");
    },
  });
  const reindex = useMutation({
    mutationFn: (values: IndexForm) =>
      api.post<KnowledgeBase>(`/knowledge-bases/${base.id}/reindex`, toIndexSettings(values)),
    onSuccess: async (saved) => {
      index.reset(toIndexForm(saved));
      await refresh();
      toast.success("Processing all documents again");
      router.replace(`/knowledge/${base.id}?tab=documents`, { scroll: false });
    },
  });
  const remove = useMutation({
    mutationFn: () => api.delete(`/knowledge-bases/${base.id}`),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ["knowledge-bases", base.id] });
      void refresh();
      router.push("/knowledge");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });

  return (
    <div className="space-y-8">
      {readOnly && (
        <p className="text-sm text-muted-foreground">
          Your role can view these settings but not change them.
        </p>
      )}
      <Part title="Details">
        <form noValidate onSubmit={details.handleSubmit((values) => save.mutate(values))}>
          <fieldset disabled={readOnly}>
            <FieldGroup>
              <TextField form={details} name="name" label="Name" />
              <TextField form={details} name="description" label="Description (optional)" />
              {save.error && <FieldError>{errorMessage(save.error)}</FieldError>}
              {!readOnly && (
                <Button
                  type="submit"
                  className="w-fit"
                  disabled={save.isPending || !details.formState.isDirty}
                >
                  Save
                </Button>
              )}
            </FieldGroup>
          </fieldset>
        </form>
      </Part>
      <Part
        title="Search index"
        text="Changing these settings processes every document again. Until a document is ready, it cannot be found."
      >
        <form noValidate onSubmit={(event) => event.preventDefault()}>
          <fieldset disabled={readOnly}>
            <FieldGroup>
              <IndexFields form={index} />
              {reindex.error && <FieldError>{errorMessage(reindex.error)}</FieldError>}
              {!readOnly && (
                <div>
                  <ConfirmButton
                    label="Process all documents again"
                    title="Process all documents again?"
                    description="The current index is replaced. Documents cannot be found until they are ready, and the embedding provider may charge for them."
                    onConfirm={() => void index.handleSubmit((values) => reindex.mutate(values))()}
                  />
                </div>
              )}
            </FieldGroup>
          </fieldset>
        </form>
      </Part>
      {!readOnly && (
        <Part title="Delete" text="Removes the knowledge base, its documents and their files.">
          <ConfirmButton
            label="Delete knowledge base"
            title={`Delete ${base.name}?`}
            description="All documents and files are removed. Agents that use it can no longer search it. This cannot be undone."
            onConfirm={() => remove.mutate()}
          />
        </Part>
      )}
    </div>
  );
}
