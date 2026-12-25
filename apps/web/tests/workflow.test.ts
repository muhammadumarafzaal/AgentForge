import { EdgeChangeset, NodeChangeset } from "@xyflow/react";
import { describe, expect, it } from "vitest";

import { diffConfigs } from "@/lib/agent-form";
import {
  comparable,
  createNode,
  readingOrder,
  references,
  runInput,
  starterDefinition,
  type NodeOf,
} from "@/lib/workflow";
import { coalesce } from "@/lib/workflow-queries";
import {
  createStudio,
  isDirty,
  toDefinition,
  type FlowEdge,
  type FlowNode,
} from "@/lib/workflow-store";

const studioWith = (...types: Parameters<typeof createNode>[0][]) => {
  const store = createStudio(starterDefinition());
  for (const type of types) store.getState().addNode(type);
  return store;
};
const ids = (store: ReturnType<typeof createStudio>) => store.getState().nodes.map((n) => n.id);

describe("workflow store", () => {
  it("gives new steps unique ids and names, and selects them", () => {
    const store = studioWith("tool", "tool", "human_approval");
    expect(ids(store)).toEqual(["start", "end", "tool", "tool_2", "approval"]);
    const { nodes } = store.getState();
    expect(nodes[3].data.node.name).toBe("Tool 2");
    expect(nodes.filter((node) => node.selected).map((node) => node.id)).toEqual(["approval"]);
  });

  it("replaces a connection, but lets a parallel step have several", () => {
    const store = studioWith("tool", "transform", "parallel");
    const { connect } = store.getState();
    connect("start", null, "tool");
    const from = (id: string) =>
      store
        .getState()
        .edges.filter((edge) => edge.source === id)
        .map((edge) => edge.target);
    expect(from("start")).toEqual(["tool"]);
    connect("parallel", null, "tool");
    connect("parallel", null, "transform");
    connect("parallel", null, "transform");
    expect(from("parallel")).toEqual(["tool", "transform"]);
  });

  it("undoes and redoes typing as one step", () => {
    const store = studioWith("tool");
    const { updateNode, undo, redo } = store.getState();
    const node = () => store.getState().nodes[2].data.node;
    for (const name of ["C", "Ca", "Calc"]) updateNode({ ...node(), name }, "name");
    undo();
    expect(node().name).toBe("Tool");
    redo();
    expect(node().name).toBe("Calc");
    undo();
    undo();
    expect(ids(store)).toEqual(["start", "end"]);
    undo();
    expect(ids(store)).toEqual(["start", "end"]);
  });

  it("makes each drag one step and ignores selection and measuring", () => {
    const store = studioWith();
    const { changeNodes, changeEdges, undo } = store.getState();
    const drag = (x: number, dragging: boolean) =>
      changeNodes(
        new NodeChangeset<FlowNode>([
          { id: "end", type: "position", position: { x, y: 0 }, dragging },
        ]),
      );
    changeNodes(new NodeChangeset<FlowNode>([{ id: "end", type: "select", selected: true }]));
    changeEdges(
      new EdgeChangeset<FlowEdge>([{ id: "start-end", type: "select", selected: true }]),
    );
    expect(isDirty(store.getState())).toBe(false);
    for (const x of [700, 720]) drag(x, true);
    drag(750, false);
    drag(800, true);
    drag(810, false);
    expect(store.getState().past).toHaveLength(2);
    undo();
    expect(store.getState().nodes[1].position.x).toBe(750);
    undo();
    expect(store.getState().nodes[1].position.x).toBe(640);
    expect(isDirty(store.getState())).toBe(false);
  });

  it("deletes a step together with its connections and brings both back", () => {
    const store = studioWith("tool");
    const { connect, remove, undo } = store.getState();
    connect("start", null, "tool");
    connect("tool", null, "end");
    remove(["tool"]);
    expect(store.getState().edges).toEqual([]);
    undo();
    expect(store.getState().edges).toHaveLength(2);
  });

  it("keeps connections attached when a route is renamed, and drops those of a removed one", () => {
    const store = studioWith("router");
    const { connect, updateNode, renameBranch, undo } = store.getState();
    connect("router", "route_1", "end");
    const router = store.getState().nodes[2].data.node as NodeOf<"router">;
    const routes = [{ ...router.config.routes[0], key: "urgent" }];
    updateNode({ ...router, config: { routes } }, "route-key-0");
    renameBranch("router", "route_1", "urgent");
    const branch = () => store.getState().edges.find((e) => e.source === "router")?.sourceHandle;
    expect(branch()).toBe("urgent");
    undo();
    expect(branch()).toBe("route_1");
    renameBranch("router", "route_1", null);
    expect(branch()).toBeUndefined();
  });

  it("round-trips a definition and knows when it is saved", () => {
    const store = studioWith("condition");
    store.getState().connect("condition", "false", "end");
    const edge = store.getState().edges.at(-1)!;
    store.getState().limitLoop(edge.id, 3);
    expect(isDirty(store.getState())).toBe(true);
    const definition = toDefinition(store.getState());
    expect(definition.edges.at(-1)).toMatchObject({ branch: "false", max_iterations: 3 });
    store.getState().markSaved(definition);
    expect(isDirty(store.getState())).toBe(false);
    expect(toDefinition(createStudio(definition).getState())).toEqual(definition);
  });
});

describe("workflow definitions", () => {
  it("offers only the input and the steps that come before", () => {
    const definition = starterDefinition();
    const start = definition.nodes[0] as NodeOf<"start">;
    start.config.inputs = [{ name: "topic", type: "text", required: true }];
    definition.nodes.push(
      createNode("tool", new Set(), { x: 0, y: 0 }),
      createNode("llm", new Set(), { x: 0, y: 0 }),
    );
    definition.edges = [
      { id: "1", source: "start", target: "tool" },
      { id: "2", source: "tool", target: "end" },
      { id: "3", source: "start", target: "llm" },
    ];
    expect(references(definition, "end").map((r) => r.value)).toEqual([
      "input.topic",
      "nodes.tool.text",
    ]);
    expect(references(definition, "start")).toEqual([]);
  });

  it("lists steps along their connections, even in a loop", () => {
    const definition = starterDefinition();
    definition.nodes.unshift(createNode("tool", new Set(), { x: 0, y: 0 }));
    definition.nodes.push(createNode("join", new Set(), { x: 0, y: 0 }));
    definition.edges = [
      { id: "1", source: "start", target: "tool" },
      { id: "2", source: "tool", target: "start" },
      { id: "3", source: "tool", target: "end" },
    ];
    expect(readingOrder(definition).map((node) => node.id)).toEqual([
      "start",
      "tool",
      "end",
      "join",
    ]);
  });

  it("lists a step after every branch that leads to it", () => {
    const definition = starterDefinition();
    for (const type of ["parallel", "tool", "llm", "join"] as const)
      definition.nodes.push(createNode(type, new Set(), { x: 0, y: 0 }));
    definition.edges = [
      ["start", "parallel"],
      ["parallel", "tool"],
      ["parallel", "llm"],
      ["tool", "join"],
      ["llm", "join"],
      ["join", "end"],
    ].map(([source, target]) => ({ id: `${source}-${target}`, source, target }));
    expect(readingOrder(definition).map((node) => node.id)).toEqual([
      "start",
      "parallel",
      "tool",
      "llm",
      "join",
      "end",
    ]);
  });

  it("reads form values as the declared types", () => {
    const field = (name: string, type: "text" | "number" | "boolean") => ({
      name,
      type,
      required: false,
    });
    const fields = [field("a", "text"), field("b", "number"), field("c", "boolean"), field("d", "text")];
    expect(runInput(fields, { a: "1", b: "2.5" })).toEqual({ a: "1", b: 2.5, c: false });
  });
});

it("compares versions by what they do, not by where the steps are", () => {
  const before = starterDefinition();
  const moved = structuredClone(before);
  moved.nodes[1].position = { x: 5, y: 5 };
  moved.edges[0].id = "another id";
  expect(diffConfigs(comparable(before), comparable(moved))).toEqual([]);

  const tool = createNode("tool", new Set(), { x: 0, y: 0 });
  const after = structuredClone(before);
  after.nodes.push({ ...tool, name: "Add" });
  after.edges = [
    { id: "a", source: "start", target: "tool", branch: null },
    { id: "b", source: "tool", target: "end", branch: null },
  ];
  expect(diffConfigs(comparable(before), comparable(after))).toEqual([
    expect.objectContaining({ path: "steps.tool", before: "Not set" }),
    { path: "connections.start", before: "End", after: "Add" },
    { path: "connections.tool", before: "Not set", after: "End" },
  ]);
});

it("reloads a run once more after a burst of events, one request at a time", async () => {
  const pending: (() => void)[] = [];
  const reload = coalesce(() => new Promise<void>((resolve) => pending.push(resolve)));
  const done = reload();
  for (let event = 0; event < 10; event++) void reload();
  expect(pending).toHaveLength(1);
  pending[0]();
  await expect.poll(() => pending.length).toBe(2);
  pending[1]();
  await done;
  expect(pending).toHaveLength(2);
});
