"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { MessageSquarePlus, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useRef, useState } from "react";
import { toast } from "sonner";

import { Composer, type Draft } from "@/components/assistant/composer";
import { ModelForm } from "@/components/assistant/model-form";
import { Turn } from "@/components/assistant/turn";
import { ConfirmButton } from "@/components/confirm-button";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button, buttonVariants } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api";
import {
  isFinished,
  threadKey,
  useAssistantStatus,
  useAssistantThread,
  useAssistantThreads,
  type AssistantInfo,
  type AssistantStatus,
  type AssistantTurn,
} from "@/lib/assistant";
import { useSession } from "@/lib/session";

const NOTHING: Draft = { text: "", assistant: null };

/** Why nobody can answer, and what to do about it. */
function Unavailable({
  status,
  onChooseModel,
}: {
  status: AssistantStatus;
  onChooseModel: () => void;
}) {
  const { can } = useSession();
  const manages = can("providers:manage");
  const integrations = (
    <Link href="/integrations" className={buttonVariants()}>
      Open Integrations
    </Link>
  );
  if (status.status === "no_real_provider")
    return (
      <EmptyState
        icon={Sparkles}
        title="Assistants need a real model provider"
        action={manages && integrations}
      >
        Your organization has none that is enabled. The mock provider calls no model, so it cannot
        answer questions.{" "}
        {manages ? "Connect a provider and add a model." : "Ask an administrator to connect one."}
      </EmptyState>
    );
  if (status.status === "provider_disabled")
    return (
      <EmptyState
        icon={Sparkles}
        title="The provider of the assistants is disabled"
        action={
          manages && (
            <div className="flex flex-wrap justify-center gap-2">
              {integrations}
              <Button variant="outline" onClick={onChooseModel}>
                Choose another model
              </Button>
            </div>
          )
        }
      >
        {manages
          ? "Enable it again, or let another model answer."
          : "Ask an administrator to enable it again."}
      </EmptyState>
    );
  return (
    <EmptyState
      icon={Sparkles}
      title="No model was chosen for the assistants"
      action={manages && <Button onClick={onChooseModel}>Choose a model</Button>}
    >
      {manages
        ? "Choose which of your organization's models answers."
        : "Ask an administrator to choose the model that answers."}
    </EmptyState>
  );
}

function Introduction({
  assistants,
  onSuggestion,
}: {
  assistants: AssistantInfo[];
  onSuggestion: (draft: Draft) => void;
}) {
  const specialists = assistants.filter((assistant) => assistant.key !== "supervisor");
  return (
    <div>
      <p className="mb-4 max-w-2xl text-sm text-muted-foreground">
        Ask anything about your projects. The Platform Supervisor passes your question to the right
        specialist. Assistants see only what you may see, and they change nothing without your
        confirmation.
      </p>
      <ul aria-label="Assistants" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {specialists.map((assistant) => (
          <li key={assistant.key} className="flex flex-col rounded-lg border bg-card p-4">
            <h2 className="text-sm font-medium">{assistant.name}</h2>
            <p className="mt-1 flex-1 text-sm text-muted-foreground">{assistant.description}</p>
            <ul className="mt-3 space-y-1.5">
              {assistant.suggestions.map((text) => (
                <li key={text}>
                  <button
                    type="button"
                    onClick={() => onSuggestion({ text, assistant: assistant.key })}
                    className="w-full rounded-md border px-2.5 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {text}
                  </button>
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** What a screen reader is told while an answer is made and when it is there. */
function announcement(turn: AssistantTurn | undefined, assistant: AssistantInfo | undefined) {
  if (!turn || !assistant) return "";
  if (!isFinished(turn)) return "Your question is being answered.";
  if (turn.status !== "succeeded") return "This question was not answered.";
  const proposals = turn.proposal_ids.length;
  const review = proposals === 1 ? "1 proposal waits" : `${proposals} proposals wait`;
  return `${assistant.name} answered.${proposals ? ` ${review} for your review.` : ""}`;
}

function Conversation({ status }: { status: AssistantStatus }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { can } = useSession();
  const threadId = useSearchParams().get("thread");
  const threads = useAssistantThreads(true);
  const thread = useAssistantThread(threadId);
  const input = useRef<HTMLTextAreaElement>(null);
  const [draft, setDraft] = useState(NOTHING);
  const [choosing, setChoosing] = useState(false);

  const open = (id: string | null) =>
    router.replace(id ? `/assistant?thread=${id}` : "/assistant", { scroll: false });
  const remove = useMutation({
    mutationFn: (id: string) => api.delete(`/assistant/threads/${id}`),
    onSuccess: (_, id) => {
      open(null);
      queryClient.removeQueries({ queryKey: threadKey(id) });
      void queryClient.invalidateQueries({ queryKey: ["assistant", "threads"] });
      toast("Conversation deleted");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });

  const names = new Map(status.assistants.map((assistant) => [assistant.key, assistant]));
  const turns = threadId ? (thread.data?.turns ?? []) : [];
  const latest = turns.at(-1);
  const last = latest && names.get(latest.path.at(-1)!.assistant);
  const active = latest && !isFinished(latest) ? latest : undefined;
  const ready = status.status === "ready";
  const items = threads.data?.items ?? [];
  return (
    <>
      <PageHeader
        title="Assistant"
        description={
          ready && status.model
            ? `Answers come from ${status.model.model} on ${status.model.provider_name}.`
            : undefined
        }
        actions={
          ready &&
          can("providers:manage") && (
            <Button variant="outline" onClick={() => setChoosing(true)}>
              Change model
            </Button>
          )
        }
      />
      {(items.length > 0 || threadId) && (
        <div className="mb-6 flex flex-wrap items-center gap-2">
          <Picker
            aria-label="Conversation"
            className="w-64 max-w-full"
            value={threadId ?? "new"}
            onChange={(value) => open(value === "new" ? null : value)}
            options={[
              { value: "new", label: "New conversation" },
              ...items.map(({ id, title }) => ({ value: id, label: title })),
            ]}
          />
          {threadId && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                open(null);
                input.current?.focus();
              }}
            >
              <MessageSquarePlus aria-hidden /> New conversation
            </Button>
          )}
          {threadId && !active && (
            <ConfirmButton
              label="Delete"
              aria-label="Delete conversation"
              title="Delete this conversation?"
              description="Its questions, answers and open proposals are deleted. What you confirmed stays."
              onConfirm={() => remove.mutate(threadId)}
            />
          )}
        </div>
      )}
      <p role="status" className="sr-only">
        {announcement(latest, last)}
      </p>
      <div className="space-y-6">
        {!threadId ? (
          ready && (
            <Introduction
              assistants={status.assistants}
              onSuggestion={(suggestion) => {
                setDraft(suggestion);
                input.current?.focus();
              }}
            />
          )
        ) : thread.error ? (
          <ErrorState error={thread.error} onRetry={() => void thread.refetch()} />
        ) : !thread.data ? (
          <ListSkeleton rows={3} />
        ) : (
          <ol aria-label="Conversation" className="mx-auto max-w-3xl space-y-8">
            {turns.map((turn) => (
              <Turn key={turn.id} turn={turn} names={names} latest={turn === latest} />
            ))}
          </ol>
        )}
        <div className="mx-auto max-w-3xl">
          {ready ? (
            <Composer
              assistants={status.assistants}
              threadId={threadId}
              last={last}
              active={active}
              draft={draft}
              onDraft={setDraft}
              onThread={open}
              inputRef={input}
            />
          ) : (
            <Unavailable status={status} onChooseModel={() => setChoosing(true)} />
          )}
        </div>
      </div>
      {choosing && <ModelForm current={status.model} onClose={() => setChoosing(false)} />}
    </>
  );
}

function Assistant() {
  const { can } = useSession();
  const status = useAssistantStatus();
  if (status.error)
    return <ErrorState error={status.error} onRetry={() => void status.refetch()} />;
  if (!status.data) return <ListSkeleton />;
  if (!can("agents:run"))
    return (
      <>
        <PageHeader title="Assistant" />
        <EmptyState icon={Sparkles} title="Your role cannot ask assistants">
          Answers use your organization&apos;s model provider. Ask an administrator for a role that
          can run agents.
        </EmptyState>
      </>
    );
  return <Conversation status={status.data} />;
}

export default function AssistantPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <Assistant />
    </Suspense>
  );
}
