"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { SendHorizontal, Square } from "lucide-react";
import type { RefObject } from "react";
import { toast } from "sonner";

import { Picker } from "@/components/picker";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { api, errorMessage } from "@/lib/api";
import {
  threadKey,
  type AssistantInfo,
  type AssistantKey,
  type AssistantThreadDetail,
  type AssistantTurn,
} from "@/lib/assistant";

const AUTOMATIC = "automatic";

export type Draft = { text: string; assistant: AssistantKey | null };

export function Composer({
  assistants,
  threadId,
  last,
  active,
  draft,
  onDraft,
  onThread,
  inputRef,
}: {
  assistants: AssistantInfo[];
  threadId: string | null;
  /** The assistant that answered last. It goes on unless another one is chosen. */
  last: AssistantInfo | undefined;
  /** The turn that is being answered. */
  active: AssistantTurn | undefined;
  draft: Draft;
  onDraft: (draft: Draft) => void;
  onThread: (id: string) => void;
  inputRef: RefObject<HTMLTextAreaElement | null>;
}) {
  const queryClient = useQueryClient();
  const ask = useMutation({
    mutationFn: () =>
      api.post<AssistantTurn>("/assistant/messages", {
        thread_id: threadId,
        assistant: draft.assistant,
        input: draft.text,
      }),
    onSuccess: (turn) => {
      queryClient.setQueryData<AssistantThreadDetail>(threadKey(turn.thread_id), (thread) =>
        thread
          ? { ...thread, turns: [...thread.turns, turn] }
          : {
              id: turn.thread_id,
              title: turn.question,
              created_at: turn.created_at,
              updated_at: turn.created_at,
              turns: [turn],
            },
      );
      void queryClient.invalidateQueries({ queryKey: ["assistant", "threads"] });
      onDraft({ text: "", assistant: null });
      onThread(turn.thread_id);
      // The button that was pressed is replaced.
      inputRef.current?.focus();
    },
  });
  const stop = useMutation({
    mutationFn: () => api.post(`/assistant/runs/${active?.id}/cancel`),
    onSuccess: () => inputRef.current?.focus(),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const canSend = Boolean(draft.text.trim()) && !active && !ask.isPending;
  return (
    <form
      className="rounded-lg border bg-card p-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (canSend) ask.mutate();
      }}
    >
      <Label htmlFor="assistant-input" className="sr-only">
        Message
      </Label>
      <Textarea
        id="assistant-input"
        ref={inputRef}
        className="max-h-64 min-h-20"
        value={draft.text}
        maxLength={20_000}
        onChange={(event) => onDraft({ ...draft, text: event.target.value })}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && canSend) ask.mutate();
        }}
        placeholder="Describe what you need"
      />
      {ask.error && (
        <p role="alert" className="mt-2 text-sm text-destructive">
          {errorMessage(ask.error)}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Picker
          aria-label="Assistant"
          className="sm:w-72"
          value={draft.assistant ?? AUTOMATIC}
          onChange={(value) =>
            onDraft({ ...draft, assistant: value === AUTOMATIC ? null : (value as AssistantKey) })
          }
          options={[
            {
              value: AUTOMATIC,
              label: last ? `Continue with ${last.name}` : "Choose the assistant for me",
            },
            ...assistants
              // Without a conversation the supervisor is what "for me" means.
              .filter((assistant) => last || assistant.key !== "supervisor")
              .map(({ key, name }) => ({ value: key, label: name })),
          ]}
        />
        <span className="ml-auto hidden text-xs text-muted-foreground sm:block">Ctrl + Enter</span>
        {active ? (
          <Button
            type="button"
            variant="outline"
            disabled={stop.isPending}
            onClick={() => stop.mutate()}
          >
            <Square aria-hidden /> Stop
          </Button>
        ) : (
          <Button type="submit" className="max-sm:ml-auto" disabled={!canSend}>
            <SendHorizontal aria-hidden /> Send
          </Button>
        )}
      </div>
    </form>
  );
}
