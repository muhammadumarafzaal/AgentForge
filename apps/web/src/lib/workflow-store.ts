import type { Edge, EdgeChangeset, Node, NodeChangeset } from "@xyflow/react";
import { createStore } from "zustand/vanilla";

import type { WorkflowDefinition } from "./api";
import { createNode, type NodeType, type WorkflowNode } from "./workflow";

export type FlowNode = Node<{ node: WorkflowNode }, "step">;
export type FlowEdge = Edge<{ maxIterations: number | null }>;
type Graph = { nodes: FlowNode[]; edges: FlowEdge[]; timeout: number };
type Point = { x: number; y: number };

export type Studio = Graph & {
  /** The definition as it was last loaded or saved. */
  saved: string;
  past: Graph[];
  future: Graph[];
  /** Names the change made last. Further changes with this name join its undo step. */
  step: string | null;
  changeNodes: (changes: NodeChangeset<FlowNode>) => void;
  changeEdges: (changes: EdgeChangeset<FlowEdge>) => void;
  addNode: (type: NodeType, position?: Point) => void;
  updateNode: (node: WorkflowNode, step: string) => void;
  connect: (source: string, branch: string | null, target: string) => void;
  limitLoop: (edgeId: string, maxIterations: number | null) => void;
  renameBranch: (nodeId: string, from: string, to: string | null) => void;
  setTimeout: (seconds: number) => void;
  remove: (ids: string[]) => void;
  select: (id: string | null) => void;
  undo: () => void;
  redo: () => void;
  load: (definition: WorkflowDefinition) => void;
  /** Takes the definition as it was sent, because the server may write it differently. */
  markSaved: (definition: WorkflowDefinition) => void;
};

const HISTORY = 100;

function toGraph(definition: WorkflowDefinition): Graph {
  return {
    nodes: definition.nodes.map((node) => ({
      id: node.id,
      type: "step",
      position: node.position,
      data: { node },
    })),
    edges: definition.edges.map((edge) => ({
      id: edge.id,
      source: edge.source,
      target: edge.target,
      sourceHandle: edge.branch ?? null,
      data: { maxIterations: edge.max_iterations ?? null },
    })),
    timeout: definition.limits.timeout_seconds,
  };
}

export function toDefinition({ nodes, edges, timeout }: Graph): WorkflowDefinition {
  return {
    schema_version: 1,
    nodes: nodes.map(({ position, data }) => ({
      ...data.node,
      position: { x: Math.round(position.x), y: Math.round(position.y) },
    })),
    edges: edges.map((edge) => ({
      id: edge.id,
      source: edge.source,
      target: edge.target,
      branch: edge.sourceHandle ?? null,
      max_iterations: edge.data?.maxIterations ?? null,
    })),
    limits: { timeout_seconds: timeout },
  };
}

const serialize = (graph: Graph) => JSON.stringify(toDefinition(graph));
export const isDirty = (studio: Studio) => serialize(studio) !== studio.saved;

const snapshot = ({ nodes, edges, timeout }: Graph): Graph => ({ nodes, edges, timeout });

export function createStudio(definition: WorkflowDefinition) {
  const initial = toGraph(definition);
  return createStore<Studio>()((set, get) => {
    /** Apply a change that can be undone. */
    const change = (step: string | null, next: (graph: Graph) => Partial<Graph>) =>
      set((state) => ({
        ...next(state),
        past:
          step && step === state.step
            ? state.past
            : [...state.past, snapshot(state)].slice(-HISTORY),
        future: [],
        step,
      }));

    return {
      ...initial,
      saved: serialize(initial),
      past: [],
      future: [],
      step: null,

      changeNodes(changes) {
        const moves = changes.getByType("position");
        const apply = ({ nodes }: Graph) => ({ nodes: changes.applyTo(nodes) });
        if (moves.length === 0) return set(apply);
        change("move", apply);
        // The next drag is a step of its own.
        if (moves.some((move) => !move.dragging)) set({ step: null });
      },
      changeEdges: (changes) => set(({ edges }) => ({ edges: changes.applyTo(edges) })),

      addNode(type, position) {
        const { nodes } = get();
        const anchor = nodes.find((n) => n.selected) ?? nodes.at(-1);
        const free = { x: (anchor?.position.x ?? 0) + 60, y: (anchor?.position.y ?? 0) + 140 };
        while (nodes.some((n) => Math.hypot(n.position.x - free.x, n.position.y - free.y) < 60))
          free.y += 120;
        const node = createNode(type, new Set(nodes.map((n) => n.id)), position ?? free);
        change(null, () => ({
          nodes: [
            ...nodes.map((n) => ({ ...n, selected: false })),
            { id: node.id, type: "step", position: node.position, data: { node }, selected: true },
          ],
          edges: get().edges.map((e) => ({ ...e, selected: false })),
        }));
      },

      updateNode: (node, step) =>
        change(`${node.id}:${step}`, ({ nodes }) => ({
          nodes: nodes.map((n) => (n.id === node.id ? { ...n, data: { node } } : n)),
        })),

      connect(source, branch, target) {
        const { nodes, edges } = get();
        const type = nodes.find((n) => n.id === source)?.data.node.type;
        const same = (e: FlowEdge) => e.source === source && (e.sourceHandle ?? null) === branch;
        if (edges.some((e) => same(e) && e.target === target)) return;
        const edge: FlowEdge = {
          id: `edge-${crypto.randomUUID().slice(0, 13)}`,
          source,
          target,
          sourceHandle: branch,
          data: { maxIterations: null },
        };
        // Only a parallel node can lead to several nodes at once.
        change(null, () => ({
          edges: [...(type === "parallel" ? edges : edges.filter((e) => !same(e))), edge],
        }));
      },

      limitLoop: (edgeId, maxIterations) =>
        change(`${edgeId}:limit`, ({ edges }) => ({
          edges: edges.map((e) => (e.id === edgeId ? { ...e, data: { maxIterations } } : e)),
        })),

      // Joins the step of the settings change it belongs to.
      renameBranch: (nodeId, from, to) =>
        set(({ edges }) => ({
          edges: edges.flatMap((e) => {
            if (e.source !== nodeId || e.sourceHandle !== from) return [e];
            return to === null ? [] : [{ ...e, sourceHandle: to }];
          }),
        })),

      setTimeout: (seconds) => change("timeout", () => ({ timeout: seconds })),

      remove(ids) {
        const gone = new Set(ids);
        change(null, ({ nodes, edges }) => ({
          nodes: nodes.filter((n) => !gone.has(n.id)),
          edges: edges.filter((e) => ![e.id, e.source, e.target].some((id) => gone.has(id))),
        }));
      },

      select: (id) =>
        set(({ nodes, edges }) => ({
          nodes: nodes.map((n) => ({ ...n, selected: n.id === id })),
          edges: edges.map((e) => ({ ...e, selected: e.id === id })),
        })),

      undo: () =>
        set((state) => {
          const previous = state.past.at(-1);
          if (!previous) return state;
          const future = [snapshot(state), ...state.future];
          return { ...previous, past: state.past.slice(0, -1), future, step: null };
        }),
      redo: () =>
        set((state) => {
          const [next, ...future] = state.future;
          if (!next) return state;
          return { ...next, past: [...state.past, snapshot(state)], future, step: null };
        }),

      load: (next) => change(null, () => toGraph(next)),
      markSaved: (next) => set({ saved: serialize(toGraph(next)) }),
    };
  });
}

export type StudioStore = ReturnType<typeof createStudio>;
