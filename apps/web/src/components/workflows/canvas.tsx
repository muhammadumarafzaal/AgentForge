"use client";

import "@xyflow/react/dist/style.css";

import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  type ReactFlowProps,
} from "@xyflow/react";
import { useTheme } from "next-themes";
import { useMemo, type ReactNode } from "react";

import { StepNode } from "@/components/workflows/step-node";
import type { WorkflowDefinition } from "@/lib/api";
import { createStudio, type FlowEdge, type FlowNode } from "@/lib/workflow-store";

const NODE_TYPES = { step: StepNode };
const EDGE_DEFAULTS = {
  type: "smoothstep",
  markerEnd: { type: MarkerType.ArrowClosed, width: 18, height: 18 },
};

const FIT = { maxZoom: 1, padding: "32px" } as const;

export function Canvas({
  edges = [],
  children,
  ...props
}: ReactFlowProps<FlowNode, FlowEdge> & { children?: ReactNode }) {
  const { resolvedTheme } = useTheme();
  const labelled = useMemo(
    () =>
      edges.map((edge) => ({
        ...edge,
        ...EDGE_DEFAULTS,
        label: edge.data?.maxIterations ? `At most ${edge.data.maxIterations} times` : undefined,
      })),
    [edges],
  );
  return (
    <ReactFlow
      nodeTypes={NODE_TYPES}
      edges={labelled}
      forceColorMode={resolvedTheme === "light" ? "light" : "dark"}
      fitView
      fitViewOptions={FIT}
      minZoom={0.2}
      maxZoom={1.5}
      className="workflow-canvas"
      {...props}
    >
      <Background gap={20} />
      <Controls showInteractive={false} fitViewOptions={FIT} />
      {children}
    </ReactFlow>
  );
}

/** A workflow that can be looked at, but not changed. */
export function StaticCanvas({ definition }: { definition: WorkflowDefinition }) {
  const { nodes, edges } = useMemo(() => createStudio(definition).getState(), [definition]);
  return (
    <Canvas
      nodes={nodes}
      edges={edges}
      nodesDraggable={false}
      nodesConnectable={false}
      nodesFocusable={false}
      edgesFocusable={false}
      elementsSelectable={false}
    />
  );
}
