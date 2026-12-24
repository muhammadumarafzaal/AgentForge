"use client";

import Link from "next/link";
import { Controller, useWatch, type UseFormReturn } from "react-hook-form";

import { Section } from "@/components/agents/config-fields";
import { RetrievalFields } from "@/components/knowledge/retrieval-fields";
import { TextField } from "@/components/text-field";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldLabel,
} from "@/components/ui/field";
import type { ConfigForm } from "@/lib/agent-form";
import { errorMessage } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import { useKnowledgeBases, type MemoryNamespace } from "@/lib/knowledge";

type Choice = { value: string; label: string; description: string };

function CheckList({
  id,
  value,
  onChange,
  choices,
}: {
  id: string;
  value: string[];
  onChange: (value: string[]) => void;
  choices: Choice[];
}) {
  return (
    <div className="space-y-4">
      {choices.map((choice) => (
        <Field key={choice.value} orientation="horizontal">
          <Checkbox
            id={`${id}-${choice.value}`}
            checked={value.includes(choice.value)}
            onCheckedChange={(checked) =>
              onChange(
                checked ? [...value, choice.value] : value.filter((item) => item !== choice.value),
              )
            }
          />
          <FieldContent>
            <FieldLabel htmlFor={`${id}-${choice.value}`}>{choice.label}</FieldLabel>
            <FieldDescription>{choice.description}</FieldDescription>
          </FieldContent>
        </Field>
      ))}
    </div>
  );
}

const NAMESPACES: (Choice & { value: MemoryNamespace })[] = [
  {
    value: "user",
    label: "About each person",
    description: "Facts about whoever runs the agent. Only that person can see them.",
  },
  {
    value: "agent",
    label: "For this agent",
    description: "Shared by everyone who runs this agent.",
  },
  {
    value: "project",
    label: "Shared between agents",
    description: "Used by every agent of the project that has this turned on.",
  },
];

export function KnowledgeFields<T extends ConfigForm>({
  form: typedForm,
  projectId,
}: {
  form: UseFormReturn<T, unknown, T>;
  projectId: string;
}) {
  const form = typedForm as unknown as UseFormReturn<ConfigForm, unknown, ConfigForm>;
  const bases = useKnowledgeBases(projectId || undefined);
  const [attached, namespaces] = useWatch({
    control: form.control,
    name: ["knowledge_base_ids", "namespaces"],
  });
  const available = projectId ? (bases.data?.items ?? []) : [];
  const choices: Choice[] = [
    ...available.map((base) => ({
      value: base.id,
      label: base.name,
      description: base.description || `${formatNumber(base.documents)} documents`,
    })),
    // A deleted one has to stay visible, or it could not be removed from the agent.
    ...(bases.isSuccess
      ? attached
          .filter((id) => !available.some((base) => base.id === id))
          .map((id) => ({
            value: id,
            label: "Unavailable knowledge base",
            description: "It was deleted. Clear the box to save the agent.",
          }))
      : []),
  ];

  return (
    <>
      <Section title="Knowledge">
        <Controller
          control={form.control}
          name="knowledge_base_ids"
          render={({ field, fieldState }) => (
            <div className="space-y-3">
              <CheckList
                id="knowledge"
                value={field.value}
                onChange={field.onChange}
                choices={choices}
              />
              {bases.error && <FieldError>{errorMessage(bases.error)}</FieldError>}
              {!projectId ? (
                <FieldDescription>Choose a project to see its knowledge bases.</FieldDescription>
              ) : (
                bases.isSuccess &&
                choices.length === 0 && (
                  <FieldDescription>
                    This project has no knowledge bases.{" "}
                    <Link href="/knowledge" className="underline underline-offset-4">
                      Open the Knowledge Hub
                    </Link>{" "}
                    to create one.
                  </FieldDescription>
                )
              )}
              <FieldError errors={[fieldState.error]} />
            </div>
          )}
        />
        {attached.length > 0 && (
          <>
            <FieldDescription>
              The agent gets the tool{" "}
              <code className="font-mono text-xs text-foreground">search_knowledge</code>. It finds
              only documents that the person running the agent may read.
            </FieldDescription>
            <RetrievalFields form={form} />
          </>
        )}
      </Section>

      <Section title="Memory">
        <TextField
          form={form}
          name="history_tokens"
          label="Conversation history (tokens)"
          numeric
          description="Earlier messages are sent again up to this size. 0 sends none."
        />
        <Controller
          control={form.control}
          name="namespaces"
          render={({ field }) => (
            <Field>
              <FieldDescription>What the agent may remember between conversations</FieldDescription>
              <CheckList
                id="memory"
                value={field.value}
                onChange={field.onChange}
                choices={NAMESPACES}
              />
            </Field>
          )}
        />
        {namespaces.length > 0 && (
          <div className="grid gap-5 sm:grid-cols-2">
            <TextField
              form={form}
              name="recall_limit"
              label="Memories added to every run"
              numeric
              description="The agent can search for the others."
            />
            <TextField
              form={form}
              name="retention_days"
              label="Delete after (days)"
              numeric
              placeholder="Never"
              description="Leave empty to keep them."
            />
          </div>
        )}
      </Section>
    </>
  );
}
