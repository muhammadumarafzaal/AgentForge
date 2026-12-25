import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useReducer } from "react";

import { ApiError, request, type RunStatus } from "./api";
import { parseEvents, type ServerEvent } from "./sse";

export type RunStep =
  | { kind: "text"; text: string; done: boolean }
  | {
      kind: "tool";
      id: string;
      name: string;
      arguments: unknown;
      status?: "succeeded" | "failed";
      output?: string;
      latency?: number;
    }
  | { kind: "attempt-failed"; model: string; attempt: number; message: string };

export type LiveRun = {
  status: RunStatus;
  steps: RunStep[];
  error?: { code: string; message: string };
  connectionLost: boolean;
};

export const initialRun: LiveRun = { status: "queued", steps: [], connectionLost: false };

type Action = { event: ServerEvent } | { connectionLost: true } | { reset: true };

/** Fold one event into the live view of a run. */
export function runReducer(state: LiveRun, action: Action): LiveRun {
  if ("reset" in action) return initialRun;
  if ("connectionLost" in action) return { ...state, connectionLost: true };
  const { type } = action.event;
  const data = JSON.parse(action.event.data);
  const last = state.steps.at(-1);
  switch (type) {
    case "run.waiting_approval":
      return { ...state, status: "waiting_approval" };
    case "run.started":
    case "run.resumed":
      return { ...state, status: "running" };
    case "text.delta":
      return {
        ...state,
        steps:
          last?.kind === "text" && !last.done
            ? [...state.steps.slice(0, -1), { ...last, text: last.text + data.text }]
            : [...state.steps, { kind: "text", text: data.text, done: false }],
      };
    case "model.completed":
      return last?.kind === "text"
        ? { ...state, steps: [...state.steps.slice(0, -1), { ...last, done: true }] }
        : state;
    case "model.failed":
      return {
        ...state,
        steps: [
          ...state.steps,
          {
            kind: "attempt-failed",
            model: data.model,
            attempt: data.attempt,
            message: data.error,
          },
        ],
      };
    case "tool.started":
      return {
        ...state,
        steps: [
          ...state.steps,
          { kind: "tool", id: data.call_id, name: data.name, arguments: data.arguments },
        ],
      };
    case "tool.completed":
      return {
        ...state,
        steps: state.steps.map((step) =>
          step.kind === "tool" && step.id === data.call_id && !step.status
            ? { ...step, status: data.status, output: data.output, latency: data.latency_ms }
            : step,
        ),
      };
    case "run.succeeded":
    case "run.failed":
    case "run.cancelled": {
      const status = type.slice(4) as RunStatus;
      // The event log may have expired, in which case only the closing event remains.
      const steps: RunStep[] =
        data.output && !state.steps.some((step) => step.kind === "text")
          ? [...state.steps, { kind: "text", text: data.output, done: true }]
          : state.steps;
      return {
        ...state,
        status,
        steps,
        error: data.error_code
          ? { code: data.error_code, message: data.error_message }
          : undefined,
      };
    }
    default:
      return state;
  }
}

/**
 * Read an event stream until its run ends, resuming from the last received event if the connection
 * drops. Resolves to false when the connection could not be restored.
 */
export async function followEvents(
  path: string,
  signal: AbortSignal,
  onEvent: (event: ServerEvent) => void,
): Promise<boolean> {
  let lastId = "0";
  let failures = 0;
  while (!signal.aborted) {
    try {
      const response = await request(path, { headers: { "Last-Event-ID": lastId }, signal });
      for await (const event of parseEvents(response.body!)) {
        if (signal.aborted) return true;
        onEvent(event);
        lastId = event.id ?? lastId;
        failures = 0;
        if (isTerminal(event.type)) return true;
      }
    } catch (error) {
      if (signal.aborted) return true;
      if (error instanceof ApiError && error.status < 500) failures = MAX_RECONNECTS;
    }
    if (++failures > MAX_RECONNECTS) return false;
    await new Promise((resolve) => setTimeout(resolve, 500 * failures));
  }
  return true;
}

const isTerminal = (type: string) =>
  ["run.succeeded", "run.failed", "run.cancelled"].includes(type);
const MAX_RECONNECTS = 5;

/** Follow a run live, resuming from the last received event if the connection drops. */
export function useRunEvents(runId: string | null): LiveRun {
  const [state, dispatch] = useReducer(runReducer, initialRun);
  const queryClient = useQueryClient();

  useEffect(() => {
    if (!runId) return;
    const abort = new AbortController();
    dispatch({ reset: true });

    void followEvents(`/agent-runs/${runId}/events`, abort.signal, (event) => {
      dispatch({ event });
      if (event.type === "run.waiting_approval")
        void queryClient.invalidateQueries({ queryKey: ["approvals"] });
      if (isTerminal(event.type)) {
        void queryClient.invalidateQueries({ queryKey: ["runs"] });
        void queryClient.invalidateQueries({ queryKey: ["overview"] });
      }
    }).then((connected) => {
      if (!connected) dispatch({ connectionLost: true });
    });
    return () => abort.abort();
  }, [runId, queryClient]);

  return state;
}
