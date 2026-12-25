"use client";

import { Handle, Position, type NodeProps } from "@xyflow/react";
import { TriangleAlert } from "lucide-react";
import { useContext } from "react";

import { StatusLabel } from "@/components/run-status";
import { NodeIcon } from "@/components/workflows/node-icon";
import { NodeInfoContext } from "@/components/workflows/studio-context";
import type { NodeStatus } from "@/lib/api";
import { NODE_TYPES, outcomes } from "@/lib/workflow";
import type { FlowNode } from "@/lib/workflow-store";
import { cn } from "cn";

const BORDER: Record<NodeStatus, string> = {
  running: "border-running",
  waiting: "border-warning",
  succeeded: "border-success",
  failed: "border-destructive",
  interrupted: "border-warning",
};

const handle = "!size-3 !border-2 !border-background !bg-muted-foreground";

export function StepNode({ data: { node }, selected, isConnectable }: NodeProps<FlowNode>) {
  const { statuses, problems } = useContext(NodeInfoContext);
  const status = statuses.get(node.id);
  const count = problems.filter((problem) => problem.node_id === node.id).length;
  const ways = outcomes(node);
  const branching = ways.some((way) => way.branch !== null);
  return (
    <div
      className={cn(
        "w-56 rounded-lg border bg-card text-card-foreground",
        status && BORDER[status],
        count > 0 && !status && "border-destructive",
        selected && "ring-2 ring-ring",
      )}
    >
      {node.type !== "start" && (
        <Handle type="target" position={Position.Left} className={handle} isConnectable={isConnectable} />
      )}
      <div className="relative flex items-center gap-2.5 px-3 py-2.5">
        <NodeIcon type={node.type} className="size-4 shrink-0 text-muted-foreground" />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{node.name}</span>
          <span className="block text-xs text-muted-foreground">{NODE_TYPES[node.type].label}</span>
        </span>
        {count > 0 && (
          <span className="flex items-center gap-1 text-xs text-destructive">
            <TriangleAlert className="size-3.5" aria-hidden />
            {count}
            <span className="sr-only">{count === 1 ? "problem" : "problems"}</span>
          </span>
        )}
        {ways.length === 1 && !branching && (
          <Handle type="source" position={Position.Right} className={handle} isConnectable={isConnectable} />
        )}
      </div>
      {branching && (
        <ul className="border-t py-1">
          {ways.map((way, index) => (
            // A route key can be empty or repeated while it is being typed.
            <li key={index} className="relative px-3 py-1 text-right text-xs text-muted-foreground">
              {way.label || "Unnamed"}
              <Handle
                id={way.branch}
                type="source"
                position={Position.Right}
                className={handle}
                isConnectable={isConnectable}
              />
            </li>
          ))}
        </ul>
      )}
      {status && (
        <div className="border-t px-3 py-1.5">
          <StatusLabel status={status} className="text-xs" />
        </div>
      )}
    </div>
  );
}
