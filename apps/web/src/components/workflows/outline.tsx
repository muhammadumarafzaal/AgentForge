import { StatusLabel } from "@/components/run-status";
import { NodeIcon } from "@/components/workflows/node-icon";
import type { NodeStatus, WorkflowDefinition } from "@/lib/api";
import { NODE_TYPES, outcomeLabel, readingOrder } from "@/lib/workflow";

/** The workflow as a list of steps, for screens too small for the canvas. */
export function Outline({
  definition,
  statuses,
}: {
  definition: WorkflowDefinition;
  statuses?: Map<string, NodeStatus>;
}) {
  const names = new Map(definition.nodes.map((node) => [node.id, node.name]));
  return (
    <ol className="divide-y rounded-lg border">
      {readingOrder(definition).map((node) => {
        const status = statuses?.get(node.id);
        const next = definition.edges.filter((edge) => edge.source === node.id);
        return (
          <li key={node.id} className="px-4 py-3">
            <div className="flex items-center gap-2.5">
              <NodeIcon type={node.type} className="size-4 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate text-sm font-medium">{node.name}</span>
              {status ? (
                <StatusLabel status={status} className="text-xs" />
              ) : (
                <span className="text-xs text-muted-foreground">{NODE_TYPES[node.type].label}</span>
              )}
            </div>
            {next.length > 0 && (
              <ul className="mt-1 space-y-0.5 pl-6.5 text-xs text-muted-foreground">
                {next.map((edge) => (
                  <li key={edge.id}>
                    {outcomeLabel(node, edge.branch)}: {names.get(edge.target)}
                    {edge.max_iterations ? `, at most ${edge.max_iterations} times` : ""}
                  </li>
                ))}
              </ul>
            )}
          </li>
        );
      })}
    </ol>
  );
}
