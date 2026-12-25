"use client";

import { Trash2, X } from "lucide-react";
import { useMemo } from "react";

import { Picker } from "@/components/picker";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { NodeSettings } from "@/components/workflows/node-settings";
import {
  NumberSetting,
  SettingsContext,
  TextSetting,
} from "@/components/workflows/settings-fields";
import { useStudio } from "@/components/workflows/studio-context";
import type { WorkflowProblem } from "@/lib/api";
import {
  NODE_TYPES,
  outcomeLabel,
  outcomes,
  references,
  type WorkflowNode,
} from "@/lib/workflow";
import { toDefinition, type FlowEdge } from "@/lib/workflow-store";

const RETRYABLE = ["agent", "llm", "tool", "mcp_tool", "retriever"];

/** Connects a node without the canvas, for the keyboard and for precise work. */
function Connections({ node }: { node: WorkflowNode }) {
  const nodes = useStudio((studio) => studio.nodes);
  const edges = useStudio((studio) => studio.edges);
  const connect = useStudio((studio) => studio.connect);
  const remove = useStudio((studio) => studio.remove);
  const select = useStudio((studio) => studio.select);
  const names = new Map(nodes.map((n) => [n.id, n.data.node.name]));
  const ways = outcomes(node);
  if (ways.length === 0) return null;
  return (
    <section aria-labelledby="connections" className="space-y-3 border-t pt-4">
      <h3 id="connections" className="text-sm font-medium">
        Connections
      </h3>
      {ways.map((way, index) => {
        const taken = edges.filter(
          (edge) => edge.source === node.id && (edge.sourceHandle ?? null) === way.branch,
        );
        const targets = nodes.filter(
          (n) =>
            n.id !== node.id &&
            n.data.node.type !== "start" &&
            !taken.some((edge) => edge.target === n.id),
        );
        return (
          <div key={index} className="space-y-1.5">
            <p className="text-xs text-muted-foreground">
              {way.label}
              {way.optional && " (optional)"}
            </p>
            {taken.map((edge) => (
              <div key={edge.id} className="flex items-center gap-1 rounded-md border pl-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="min-w-0 flex-1 justify-start"
                  onClick={() => select(edge.id)}
                >
                  <span className="truncate">{names.get(edge.target)}</span>
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label={`Disconnect ${names.get(edge.target)}`}
                  onClick={() => remove([edge.id])}
                >
                  <X />
                </Button>
              </div>
            ))}
            {(taken.length === 0 || node.type === "parallel") && targets.length > 0 && (
              <Picker
                aria-label={`Connect ${way.label} to`}
                value={null}
                onChange={(target) => connect(node.id, way.branch, target)}
                options={targets.map((n) => ({ value: n.id, label: n.data.node.name }))}
                placeholder="Connect to…"
              />
            )}
          </div>
        );
      })}
    </section>
  );
}

export function NodePanel({
  node,
  projectId,
  problems,
}: {
  node: WorkflowNode;
  projectId: string;
  problems: WorkflowProblem[];
}) {
  const nodes = useStudio((studio) => studio.nodes);
  const edges = useStudio((studio) => studio.edges);
  const timeout = useStudio((studio) => studio.timeout);
  const updateNode = useStudio((studio) => studio.updateNode);
  const remove = useStudio((studio) => studio.remove);
  const context = useMemo(
    () => ({
      problems: problems.filter((problem) => problem.node_id === node.id),
      references: references(toDefinition({ nodes, edges, timeout }), node.id),
    }),
    [problems, nodes, edges, timeout, node.id],
  );
  const general = context.problems.filter((problem) => !problem.field);
  return (
    <SettingsContext value={context}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="font-medium">{NODE_TYPES[node.type].label}</h2>
          <p className="truncate font-mono text-xs text-muted-foreground">{node.id}</p>
        </div>
        <Button type="button" variant="ghost" size="sm" onClick={() => remove([node.id])}>
          <Trash2 aria-hidden /> Delete
        </Button>
      </div>
      {general.length > 0 && (
        <ul className="space-y-1 rounded-md border border-destructive/40 p-3 text-sm text-destructive">
          {general.map((problem, index) => (
            <li key={index}>{problem.message}</li>
          ))}
        </ul>
      )}
      <FieldGroup className="gap-4">
        <TextSetting
          label="Step name"
          field="name"
          value={node.name}
          onChange={(name) => updateNode({ ...node, name }, "name")}
        />
        <NodeSettings node={node} projectId={projectId} />
      </FieldGroup>
      <Connections node={node} />
      {RETRYABLE.includes(node.type) && (
        <section aria-labelledby="execution" className="space-y-4 border-t pt-4">
          <h3 id="execution" className="text-sm font-medium">
            Execution
          </h3>
          <NumberSetting
            label="Time limit (seconds)"
            field="timeout_seconds"
            min={1}
            max={900}
            value={node.timeout_seconds}
            onChange={(timeout_seconds) => updateNode({ ...node, timeout_seconds }, "timeout")}
          />
          <NumberSetting
            label="Attempts"
            field="retry.max_attempts"
            description="How often the step is tried when it fails for a reason that may pass."
            min={1}
            max={5}
            value={node.retry.max_attempts}
            onChange={(max_attempts) =>
              updateNode({ ...node, retry: { ...node.retry, max_attempts } }, "attempts")
            }
          />
          {node.retry.max_attempts > 1 && (
            <NumberSetting
              label="Wait before the second attempt (seconds)"
              field="retry.backoff_seconds"
              description="Doubles with every further attempt."
              min={0}
              max={30}
              value={node.retry.backoff_seconds}
              onChange={(backoff_seconds) =>
                updateNode({ ...node, retry: { ...node.retry, backoff_seconds } }, "backoff")
              }
            />
          )}
        </section>
      )}
    </SettingsContext>
  );
}

export function EdgePanel({ edge, problems }: { edge: FlowEdge; problems: WorkflowProblem[] }) {
  const nodes = useStudio((studio) => studio.nodes);
  const limitLoop = useStudio((studio) => studio.limitLoop);
  const remove = useStudio((studio) => studio.remove);
  const find = (id: string) => nodes.find((node) => node.id === id)?.data.node;
  const source = find(edge.source);
  const own = problems.filter((problem) => problem.edge_id === edge.id);
  const limit = edge.data?.maxIterations ?? null;
  return (
    <SettingsContext value={{ problems: own, references: [] }}>
      <div className="flex items-start justify-between gap-2">
        <h2 className="font-medium">Connection</h2>
        <Button type="button" variant="ghost" size="sm" onClick={() => remove([edge.id])}>
          <Trash2 aria-hidden /> Delete
        </Button>
      </div>
      <p className="text-sm">
        {source?.name} ({outcomeLabel(source, edge.sourceHandle)}) to {find(edge.target)?.name}
      </p>
      {own.length > 0 && (
        <ul className="space-y-1 rounded-md border border-destructive/40 p-3 text-sm text-destructive">
          {own.map((problem, index) => (
            <li key={index}>{problem.message}</li>
          ))}
        </ul>
      )}
      {edge.sourceHandle &&
        (limit === null ? (
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground">
              A connection back to an earlier step repeats part of the workflow. It needs a limit.
            </p>
            <Button type="button" variant="outline" size="sm" onClick={() => limitLoop(edge.id, 3)}>
              Limit repetitions
            </Button>
          </div>
        ) : (
          <>
            <NumberSetting
              label="Follow at most (times per run)"
              field="max_iterations"
              description="After that, the run takes the other way out of the step."
              min={1}
              max={50}
              value={limit}
              onChange={(value) => limitLoop(edge.id, value)}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => limitLoop(edge.id, null)}
            >
              Remove the limit
            </Button>
          </>
        ))}
    </SettingsContext>
  );
}

/** Shown while nothing is selected. */
export function WorkflowPanel({ problems }: { problems: WorkflowProblem[] }) {
  const nodes = useStudio((studio) => studio.nodes);
  const timeout = useStudio((studio) => studio.timeout);
  const setTimeout = useStudio((studio) => studio.setTimeout);
  const select = useStudio((studio) => studio.select);
  const names = new Map(nodes.map((node) => [node.id, node.data.node.name]));
  return (
    <>
      <h2 className="font-medium">Workflow</h2>
      <NumberSetting
        label="Time limit of a run (seconds)"
        field="limits.timeout_seconds"
        description="Waiting for an approval does not count."
        min={5}
        max={900}
        value={timeout}
        onChange={setTimeout}
      />
      <section aria-labelledby="problems" className="border-t pt-4">
        <h3 id="problems" className="text-sm font-medium">
          Problems
        </h3>
        {problems.length === 0 ? (
          <p className="mt-2 text-sm text-muted-foreground">
            None. Select a step to change its settings.
          </p>
        ) : (
          <ul className="mt-2 space-y-2">
            {problems.map((problem, index) => {
              const id = problem.node_id ?? problem.edge_id;
              const where = problem.node_id
                ? names.get(problem.node_id)
                : problem.edge_id && "Connection";
              const text = (
                <>
                  {where && <span className="block text-xs text-muted-foreground">{where}</span>}
                  {problem.message}
                </>
              );
              return (
                <li key={index} className="rounded-md border border-destructive/40 text-sm">
                  {id ? (
                    <button
                      type="button"
                      className="w-full rounded-md px-3 py-2 text-left outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring"
                      onClick={() => select(id)}
                    >
                      {text}
                    </button>
                  ) : (
                    <p className="px-3 py-2">{text}</p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </>
  );
}
