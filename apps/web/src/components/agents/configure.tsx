"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm, useWatch } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfigFields, useModelSupport } from "@/components/agents/config-fields";
import { KnowledgeFields } from "@/components/agents/knowledge-fields";
import { Button } from "@/components/ui/button";
import { FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { configSchema, toConfig, toForm } from "@/lib/agent-form";
import { api, errorMessage, type Agent, type AgentVersion } from "@/lib/api";
import { useSession } from "@/lib/session";

const schema = configSchema.extend({ note: z.string().max(500) });
type Values = z.infer<typeof schema>;

export function Configure({ agent, version }: { agent: Agent; version: AgentVersion }) {
  const { can } = useSession();
  const readOnly = !can("agents:write") || agent.archived_at !== null;
  const queryClient = useQueryClient();
  const form = useForm<Values, unknown, Values>({
    resolver: zodResolver(schema),
    defaultValues: { ...toForm(version.config), note: "" },
    disabled: readOnly,
  });
  // Read on every render: the form only tracks what was read, so an early edit would be missed.
  const { isDirty } = form.formState;
  const supports = useModelSupport(useWatch({ control: form.control, name: "primary" }));
  const save = useMutation({
    mutationFn: ({ note, ...config }: Values) =>
      api.post<AgentVersion>(`/agents/${agent.id}/versions`, {
        note,
        config: toConfig(config, supports),
      }),
    onSuccess: async (saved) => {
      form.reset({ ...toForm(saved.config), note: "" });
      await queryClient.invalidateQueries({ queryKey: ["agents"] });
      toast.success(`Saved version ${saved.number}`);
    },
  });

  return (
    <form noValidate onSubmit={form.handleSubmit((values) => save.mutate(values))}>
      <fieldset disabled={readOnly}>
        <ConfigFields form={form} projectId={agent.project_id}>
          <KnowledgeFields form={form} projectId={agent.project_id} />
        </ConfigFields>
      </fieldset>
      {!readOnly && (
        <div className="sticky bottom-0 mt-8 flex flex-wrap items-center gap-3 border-t bg-background py-4">
          <Button type="submit" disabled={save.isPending || !supports.ready || !isDirty}>
            Save version {agent.latest_version + 1}
          </Button>
          <Input
            aria-label="Version note"
            placeholder="What changed? (optional)"
            className="w-72"
            {...form.register("note")}
          />
          {save.error && <FieldError>{errorMessage(save.error)}</FieldError>}
        </div>
      )}
    </form>
  );
}
