import { useQuery } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useReducer } from "react";

import { diffConfigs, type ConfigChange } from "./agent-form";
import { api, type Page, type WorkflowDefinition } from "./api";
import type { components } from "./api-types";
import { followEvents, initialRun, runReducer, type LiveRun } from "./run-events";
import type { ServerEvent } from "./sse";

type Schemas = components["schemas"];
export type AssistantKey = Schemas["AssistantKey"];
export type AssistantInfo = Schemas["AssistantInfoOut"];
export type AssistantStatus = Schemas["AssistantStatusOut"];
export type AssistantThread = Schemas["AssistantThreadOut"];
export type AssistantThreadDetail = Schemas["AssistantThreadDetailOut"];
export type AssistantTurn = Schemas["AssistantTurnOut"];
export type Proposal = Schemas["ProposalOut"];

/** The tool with which one assistant passes a request to another. */
export const HAND_OVER = "hand_over";

export const isFinished = (turn: AssistantTurn) =>
  ["succeeded", "failed", "cancelled"].includes(turn.status);

export const useAssistantStatus = () =>
  useQuery({
    queryKey: ["assistant", "status"],
    queryFn: () => api.get<AssistantStatus>("/assistant"),
  });

export const useAssistantThreads = (enabled: boolean) =>
  useQuery({
    queryKey: ["assistant", "threads"],
    queryFn: () => api.get<Page<AssistantThread>>("/assistant/threads?limit=50"),
    enabled,
  });

export const threadKey = (id: string) => ["assistant", "thread", id];

export const useAssistantThread = (id: string | null) =>
  useQuery({
    queryKey: threadKey(id ?? ""),
    queryFn: () => api.get<AssistantThreadDetail>(`/assistant/threads/${id}`),
    enabled: id !== null,
  });

export const proposalKey = (id: string) => ["assistant", "proposal", id];

export const useProposal = (id: string) =>
  useQuery({
    queryKey: proposalKey(id),
    queryFn: () => api.get<Proposal>(`/assistant/proposals/${id}`),
  });

export type LiveTurn = { run: LiveRun; path: AssistantKey[]; proposals: string[] };
type TurnAction = { event: ServerEvent } | { connectionLost: true };

/** Fold one event into the live view of an answer. */
export function turnReducer(state: LiveTurn, action: TurnAction): LiveTurn {
  const run = runReducer(state.run, action);
  if ("event" in action) {
    const { type, data } = action.event;
    if (type === "assistant.selected")
      return { ...state, path: [...state.path, JSON.parse(data).assistant] };
    if (type === "proposal.created")
      return { ...state, proposals: [...state.proposals, JSON.parse(data).proposal_id] };
  }
  return { ...state, run };
}

/** Follow an answer live. Mount it once for every turn. */
export function useLiveTurn(turn: AssistantTurn, onEnd: () => void): LiveTurn {
  const [state, dispatch] = useReducer(turnReducer, {
    run: initialRun,
    // The events repeat every hand-over, so start with the assistant that was asked.
    path: [turn.path[0].assistant],
    proposals: [],
  });
  const ended = useEffectEvent(onEnd);
  useEffect(() => {
    const abort = new AbortController();
    void followEvents(`/assistant/runs/${turn.id}/events`, abort.signal, (event) =>
      dispatch({ event }),
    ).then((connected) => {
      if (abort.signal.aborted) return;
      if (connected) ended();
      else dispatch({ connectionLost: true });
    });
    return () => abort.abort();
  }, [turn.id]);
  return state;
}

/** Replace ids by the names the server gave for them. Ids without a name stay. */
export function withNames<T>(value: T, names: Record<string, string>): T {
  if (typeof value === "string") return (names[value] ?? value) as T;
  if (Array.isArray(value)) return value.map((item) => withNames(item, names)) as T;
  if (typeof value === "object" && value !== null)
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [key, withNames(item, names)]),
    ) as T;
  return value;
}

export type StepChange = {
  id: string;
  name: string;
  kind: "added" | "removed" | "changed";
  settings: ConfigChange[];
};
export type WorkflowChanges = {
  steps: StepChange[];
  added: string[];
  removed: string[];
  limits: ConfigChange[];
  /** Whether steps only moved on the canvas, or details differ that the lists do not name. */
  otherOnly: boolean;
};

type Node = WorkflowDefinition["nodes"][number];
type Edge = WorkflowDefinition["edges"][number];

/** What a new version of a workflow changes, by step and connection instead of by position. */
export function workflowChanges(
  before: WorkflowDefinition,
  after: WorkflowDefinition,
): WorkflowChanges {
  const old = new Map(before.nodes.map((node) => [node.id, node]));
  const now = new Map(after.nodes.map((node) => [node.id, node]));
  const content = (node: Node) => ({ ...node, position: undefined });
  const steps: StepChange[] = [];
  for (const node of after.nodes) {
    const earlier = old.get(node.id);
    const settings = earlier ? diffConfigs(content(earlier), content(node)) : [];
    if (!earlier || settings.length > 0)
      steps.push({
        id: node.id,
        name: node.name,
        kind: earlier ? "changed" : "added",
        settings,
      });
  }
  for (const node of before.nodes)
    if (!now.has(node.id))
      steps.push({ id: node.id, name: node.name, kind: "removed", settings: [] });

  const describe = (edge: Edge, nodes: Map<string, Node>) =>
    `${nodes.get(edge.source)?.name ?? edge.source}${edge.branch ? ` (${edge.branch})` : ""} → ${
      nodes.get(edge.target)?.name ?? edge.target
    }${edge.max_iterations ? `, at most ${edge.max_iterations} times` : ""}`;
  const key = (edge: Edge) =>
    JSON.stringify([edge.source, edge.branch, edge.target, edge.max_iterations]);
  const oldEdges = new Set(before.edges.map(key));
  const newEdges = new Set(after.edges.map(key));
  const added = after.edges.filter((e) => !oldEdges.has(key(e))).map((e) => describe(e, now));
  const removed = before.edges.filter((e) => !newEdges.has(key(e))).map((e) => describe(e, old));
  const limits = diffConfigs(before.limits, after.limits, "limits");
  return {
    steps,
    added,
    removed,
    limits,
    otherOnly: steps.length + added.length + removed.length + limits.length === 0,
  };
}
