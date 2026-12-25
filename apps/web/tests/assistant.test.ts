import { describe, expect, it } from "vitest";

import type { WorkflowDefinition } from "@/lib/api";
import { turnReducer, withNames, workflowChanges, type LiveTurn } from "@/lib/assistant";
import { initialRun } from "@/lib/run-events";

const start: LiveTurn = { run: initialRun, path: ["supervisor"], proposals: [] };
const fold = (...events: [string, object][]) =>
  events.reduce(
    (state, [type, data]) => turnReducer(state, { event: { type, data: JSON.stringify(data) } }),
    start,
  );

describe("turnReducer", () => {
  it("follows the hand-over, the tools, the proposal and the answer", () => {
    const state = fold(
      ["run.started", {}],
      ["tool.started", { call_id: "1", name: "hand_over", arguments: {} }],
      ["tool.completed", { call_id: "1", name: "hand_over", status: "succeeded", output: "" }],
      ["assistant.selected", { assistant: "agent_builder" }],
      ["proposal.created", { proposal_id: "p1" }],
      ["text.delta", { text: "Look " }],
      ["text.delta", { text: "at it" }],
      ["run.succeeded", { output: "Look at it" }],
    );
    expect(state.path).toEqual(["supervisor", "agent_builder"]);
    expect(state.proposals).toEqual(["p1"]);
    expect(state.run.status).toBe("succeeded");
    expect(state.run.steps.at(-1)).toMatchObject({ kind: "text", text: "Look at it" });
  });

  it("keeps what arrived when the connection is lost", () => {
    const state = turnReducer(fold(["text.delta", { text: "Half" }]), { connectionLost: true });
    expect(state.run.connectionLost).toBe(true);
    expect(state.run.steps).toHaveLength(1);
  });
});

describe("withNames", () => {
  it("replaces known ids everywhere and leaves other text alone", () => {
    const names = { "id-1": "Handbook" };
    expect(withNames({ a: ["id-1", "id-2"], b: { c: "about id-1" }, d: null }, names)).toEqual({
      a: ["Handbook", "id-2"],
      b: { c: "about id-1" },
      d: null,
    });
  });
});

describe("workflowChanges", () => {
  const node = (id: string, value = "", x = 0) => ({
    id,
    name: id.toUpperCase(),
    type: "transform",
    position: { x, y: 0 },
    config: { fields: [{ name: "text", value }] },
  });
  const edge = (source: string, target: string) => ({
    id: `${source}-${target}-${Math.random()}`,
    source,
    target,
    branch: null,
    max_iterations: null,
  });
  const definition = (nodes: object[], edges: object[], seconds = 600) =>
    ({ nodes, edges, limits: { timeout_seconds: seconds } }) as unknown as WorkflowDefinition;

  it("names steps and connections, whatever their order", () => {
    const changes = workflowChanges(
      definition([node("a"), node("b", "old"), node("c")], [edge("a", "b"), edge("b", "c")]),
      definition([node("d"), node("b", "new"), node("a")], [edge("a", "b"), edge("b", "d")], 60),
    );
    expect(changes.steps.map((step) => [step.kind, step.name])).toEqual([
      ["added", "D"],
      ["changed", "B"],
      ["removed", "C"],
    ]);
    expect(changes.steps[1].settings[0].path).toBe("config.fields");
    expect(changes.added).toEqual(["B → D"]);
    expect(changes.removed).toEqual(["B → C"]);
    expect(changes.limits).toEqual([
      { path: "limits.timeout_seconds", before: "600", after: "60" },
    ]);
    expect(changes.otherOnly).toBe(false);
  });

  it("says when steps only moved", () => {
    const changes = workflowChanges(
      definition([node("a")], []),
      definition([node("a", "", 40)], []),
    );
    expect(changes.otherOnly).toBe(true);
  });
});
