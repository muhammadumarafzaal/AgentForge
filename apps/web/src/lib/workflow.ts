import type { WorkflowDefinition } from "./api";

export type WorkflowNode = WorkflowDefinition["nodes"][number];
export type WorkflowEdge = WorkflowDefinition["edges"][number];
export type NodeType = WorkflowNode["type"];
export type NodeOf<T extends NodeType> = Extract<WorkflowNode, { type: T }>;

export const NODE_TYPES: Record<NodeType, { label: string; description: string }> = {
  start: { label: "Start", description: "Defines the input of a run" },
  end: { label: "End", description: "Returns the output of the run" },
  agent: { label: "Agent", description: "Runs a fixed version of an agent" },
  llm: { label: "Model", description: "Sends one prompt to a model" },
  tool: { label: "Tool", description: "Calls a built-in tool" },
  human_approval: { label: "Approval", description: "Waits for a person to decide" },
  condition: { label: "Condition", description: "Takes one of two paths" },
  router: { label: "Router", description: "Takes the first path that matches" },
  parallel: { label: "Parallel", description: "Starts several paths at once" },
  join: { label: "Join", description: "Waits for all parallel paths" },
  transform: { label: "Transform", description: "Builds and converts values" },
  mcp_tool: { label: "MCP tool", description: "Calls a tool of a connected server" },
  retriever: { label: "Knowledge search", description: "Finds passages in documents" },
};

export type Outcome = { branch: string | null; label: string; optional?: boolean };

/** The ways out of a node. A branch of null is the only way out. */
export function outcomes(node: WorkflowNode): Outcome[] {
  switch (node.type) {
    case "end":
      return [];
    case "condition":
      return [
        { branch: "true", label: "True" },
        { branch: "false", label: "False" },
      ];
    case "router":
      return [
        ...node.config.routes.map((route) => ({ branch: route.key, label: route.key })),
        { branch: "default", label: "Otherwise" },
      ];
    case "human_approval":
      return [
        { branch: "approved", label: "Approved" },
        { branch: "rejected", label: "Rejected", optional: true },
      ];
    default:
      return [{ branch: null, label: "Next" }];
  }
}

export function outcomeLabel(node: WorkflowNode | undefined, branch: string | null | undefined) {
  if (!branch) return "Next";
  return node ? (outcomes(node).find((o) => o.branch === branch)?.label ?? branch) : branch;
}

function outputFields(node: WorkflowNode): string[] {
  switch (node.type) {
    case "start":
      return node.config.inputs.map((input) => input.name);
    case "agent":
    case "llm":
    case "tool":
    case "mcp_tool":
      return ["text"];
    case "retriever":
      return ["text", "results"];
    case "condition":
    case "router":
      return ["branch", "loop_limit_reached"];
    case "transform":
      return node.config.fields.map((field) => field.name);
    case "human_approval":
      return ["decision", "comment"];
    default:
      return [];
  }
}

export type Reference = { value: string; label: string };

/** The values that can exist when a node runs: the input, and the output of the nodes before it. */
export function references(
  { nodes, edges }: Pick<WorkflowDefinition, "nodes" | "edges">,
  nodeId: string,
): Reference[] {
  const before = new Set<string>();
  const queue = [nodeId];
  while (queue.length > 0) {
    const target = queue.pop();
    for (const edge of edges)
      if (edge.target === target && !before.has(edge.source)) {
        before.add(edge.source);
        queue.push(edge.source);
      }
  }
  return nodes
    .filter((node) => before.has(node.id))
    .flatMap((node) =>
      outputFields(node)
        .filter(Boolean)
        .map((field) => ({
          value: node.type === "start" ? `input.${field}` : `nodes.${node.id}.${field}`,
          label: `${node.name}: ${field}`,
        })),
    );
}

export function createNode(
  type: NodeType,
  taken: ReadonlySet<string>,
  position: { x: number; y: number },
): WorkflowNode {
  const stem = type === "human_approval" ? "approval" : type;
  let number = 1;
  while (taken.has(number === 1 ? stem : `${stem}_${number}`)) number += 1;
  const id = number === 1 ? stem : `${stem}_${number}`;
  const label = NODE_TYPES[type].label;
  const base = {
    id,
    name: number === 1 ? label : `${label} ${number}`,
    position,
    retry: { max_attempts: 1, backoff_seconds: 1 },
    timeout_seconds: 120,
  };
  switch (type) {
    case "start":
      return { ...base, type, config: { inputs: [] } };
    case "end":
      return { ...base, type, config: { output: "" } };
    case "agent":
      return { ...base, type, config: { agent_version_id: "", input: "" } };
    case "llm":
      return {
        ...base,
        type,
        config: {
          model: {
            primary: { provider_id: "", model: "" },
            fallbacks: [],
            routing: "priority",
            max_output_tokens: 4096,
          },
          system_prompt: "",
          prompt: "",
        },
      };
    case "tool":
      return { ...base, type, config: { tool: "", arguments: {} } };
    case "mcp_tool":
      return { ...base, type, config: { tool_id: "", arguments: {} } };
    case "retriever":
      return {
        ...base,
        type,
        config: {
          knowledge_base_id: "",
          query: "",
          retrieval: { mode: "hybrid", top_k: 5, attributes: {} },
        },
      };
    case "condition":
      return { ...base, type, config: { match: "all", rules: [emptyRule()] } };
    case "router":
      return { ...base, type, config: { routes: [emptyRoute([])] } };
    case "transform":
      return {
        ...base,
        type,
        config: { fields: [{ name: "text", value: "", operation: "keep" }] },
      };
    case "human_approval":
      return { ...base, type, config: { title: "", message: "", expires_hours: 72 } };
    case "parallel":
    case "join":
      return { ...base, type, config: {} };
  }
}

export const emptyRule = () => ({ left: "", operator: "equals" as const, right: "" });

export function emptyRoute(taken: string[]) {
  let number = taken.length + 1;
  while (taken.includes(`route_${number}`)) number += 1;
  return { key: `route_${number}`, when: { match: "all" as const, rules: [emptyRule()] } };
}

export function starterDefinition(): WorkflowDefinition {
  return {
    schema_version: 1,
    nodes: [
      createNode("start", new Set(), { x: 0, y: 0 }),
      createNode("end", new Set(), { x: 640, y: 0 }),
    ],
    edges: [{ id: "start-end", source: "start", target: "end", branch: null }],
    limits: { timeout_seconds: 600 },
  };
}

export type InputField = NodeOf<"start">["config"]["inputs"][number];

export const inputFields = ({ nodes }: Pick<WorkflowDefinition, "nodes">): InputField[] =>
  nodes.flatMap((node) => (node.type === "start" ? node.config.inputs : []));

/** What a workflow does, arranged so that two versions can be compared setting by setting. Moving
 * a step on the canvas changes nothing. */
export function comparable({ nodes, edges, limits }: WorkflowDefinition) {
  const names = new Map(nodes.map((node) => [node.id, node.name]));
  const connections: Record<string, string> = {};
  for (const { source, target, branch } of edges) {
    const from = branch ? `${source}.${branch}` : source;
    const to = names.get(target) ?? target;
    connections[from] = connections[from] ? `${connections[from]}, ${to}` : to;
  }
  const steps = Object.fromEntries(
    nodes.map(({ id, name, type, config, retry, timeout_seconds }) => [
      id,
      { name, type, config, retry, timeout_seconds },
    ]),
  );
  return { steps, connections, limits };
}

/** Read form values as the types the workflow declares. Empty optional fields are left out. */
export function runInput(fields: InputField[], values: Record<string, string>) {
  const input: Record<string, string | number | boolean> = {};
  for (const { name, type } of fields) {
    const value = values[name] ?? "";
    if (type === "boolean") input[name] = value === "true";
    else if (value !== "") input[name] = type === "number" ? Number(value) : value;
  }
  return input;
}

/** The nodes in reading order: each after the ones leading to it, except where a loop goes back. */
export function readingOrder({ nodes, edges }: WorkflowDefinition): WorkflowNode[] {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const seen = new Set<string>();
  const ordered: WorkflowNode[] = [];
  const visit = (id: string) => {
    const node = byId.get(id);
    if (!node || seen.has(id)) return;
    seen.add(id);
    // Backwards, because a node is put in front of everything it leads to.
    for (const edge of edges.filter((e) => e.source === id).reverse()) visit(edge.target);
    ordered.unshift(node);
  };
  for (const node of nodes) if (node.type === "start") visit(node.id);
  const connected = ordered.splice(0);
  for (const node of [...nodes].reverse()) visit(node.id);
  return [...connected, ...ordered];
}
