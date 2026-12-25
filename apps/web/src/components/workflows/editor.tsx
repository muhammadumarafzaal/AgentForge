"use client";

import { ReactFlowProvider, useReactFlow } from "@xyflow/react";
import { CircleCheck, LoaderCircle, Redo2, TriangleAlert, Undo2 } from "lucide-react";
import { useEffect, useMemo, type DragEvent } from "react";

import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Canvas } from "@/components/workflows/canvas";
import { NodeIcon } from "@/components/workflows/node-icon";
import { EdgePanel, NodePanel, WorkflowPanel } from "@/components/workflows/selection-panel";
import { RunPanel } from "@/components/workflows/run-panel";
import { NodeInfoContext, useStudio } from "@/components/workflows/studio-context";
import type { Workflow, WorkflowProblem, WorkflowRun } from "@/lib/api";
import { NODE_TYPES, type NodeType } from "@/lib/workflow";
import { nodeStatuses } from "@/lib/workflow-queries";

const PALETTE: { title: string; types: NodeType[] }[] = [
  { title: "Actions", types: ["agent", "llm", "tool", "human_approval"] },
  { title: "Flow", types: ["condition", "router", "parallel", "join"] },
  { title: "Data", types: ["transform", "start", "end"] },
];
const PLANNED: NodeType[] = ["mcp_tool", "retriever"];
const DRAG_TYPE = "application/x-agentforge-node";

function Palette() {
  const addNode = useStudio((studio) => studio.addNode);
  return (
    <aside aria-label="Steps" className="w-44 shrink-0 space-y-4 overflow-y-auto border-r p-3">
      {PALETTE.map(({ title, types }) => (
        <section key={title} aria-label={title}>
          <h2 className="mb-1.5 text-xs font-medium text-muted-foreground">{title}</h2>
          <ul className="space-y-1">
            {types.map((type) => (
              <li key={type}>
                <Button
                  variant="outline"
                  size="sm"
                  className="w-full cursor-grab justify-start"
                  title={NODE_TYPES[type].description}
                  aria-label={`Add ${NODE_TYPES[type].label}`}
                  draggable
                  onDragStart={(event) => {
                    event.dataTransfer.setData(DRAG_TYPE, type);
                    event.dataTransfer.effectAllowed = "copy";
                  }}
                  onClick={() => addNode(type)}
                >
                  <NodeIcon type={type} /> {NODE_TYPES[type].label}
                </Button>
              </li>
            ))}
          </ul>
        </section>
      ))}
      <section aria-label="Not available yet">
        <h2 className="mb-1.5 text-xs font-medium text-muted-foreground">Not available yet</h2>
        <ul className="space-y-1">
          {PLANNED.map((type) => (
            <li
              key={type}
              className="flex h-7 items-center gap-1.5 px-2.5 text-[0.8rem] text-muted-foreground/70"
            >
              <NodeIcon type={type} className="size-3.5" /> {NODE_TYPES[type].label}
            </li>
          ))}
        </ul>
      </section>
    </aside>
  );
}

function EditorCanvas({ onSelect }: { onSelect: () => void }) {
  const nodes = useStudio((studio) => studio.nodes);
  const edges = useStudio((studio) => studio.edges);
  const changeNodes = useStudio((studio) => studio.changeNodes);
  const changeEdges = useStudio((studio) => studio.changeEdges);
  const connect = useStudio((studio) => studio.connect);
  const addNode = useStudio((studio) => studio.addNode);
  const remove = useStudio((studio) => studio.remove);
  const { screenToFlowPosition } = useReactFlow();
  const accepts = (event: DragEvent) => event.dataTransfer.types.includes(DRAG_TYPE);
  return (
    <Canvas
      nodes={nodes}
      edges={edges}
      onNodesChange={changeNodes}
      onEdgesChange={changeEdges}
      onNodeClick={onSelect}
      onEdgeClick={onSelect}
      isValidConnection={({ source, target }) => source !== target}
      onConnect={({ source, sourceHandle, target }) =>
        connect(source, sourceHandle ?? null, target)
      }
      deleteKeyCode={["Delete", "Backspace"]}
      onBeforeDelete={async (gone) => {
        // Removed here as one step, instead of one for the nodes and one for the connections.
        remove([...gone.nodes, ...gone.edges].map((item) => item.id));
        return false;
      }}
      onDragOver={(event) => {
        if (!accepts(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
      }}
      onDrop={(event) => {
        if (!accepts(event)) return;
        event.preventDefault();
        const type = event.dataTransfer.getData(DRAG_TYPE) as NodeType;
        const point = screenToFlowPosition({ x: event.clientX, y: event.clientY });
        addNode(type, { x: point.x - 112, y: point.y - 28 });
        onSelect();
      }}
    />
  );
}

export function ProblemCount({ problems, checking }: { problems: number; checking: boolean }) {
  return (
    <span aria-live="polite" className="flex items-center gap-1.5 text-sm text-muted-foreground">
      {checking ? (
        <>
          <LoaderCircle className="size-4 animate-spin" aria-hidden /> Checking
        </>
      ) : problems > 0 ? (
        <span className="flex items-center gap-1.5 text-destructive">
          <TriangleAlert className="size-4" aria-hidden />
          {problems} {problems === 1 ? "problem" : "problems"}
        </span>
      ) : (
        <>
          <CircleCheck className="size-4 text-success" aria-hidden /> No problems
        </>
      )}
    </span>
  );
}

export function UndoButtons() {
  const undo = useStudio((studio) => studio.undo);
  const redo = useStudio((studio) => studio.redo);
  const canUndo = useStudio((studio) => studio.past.length > 0);
  const canRedo = useStudio((studio) => studio.future.length > 0);
  return (
    <>
      <Button variant="ghost" size="icon" aria-label="Undo" disabled={!canUndo} onClick={undo}>
        <Undo2 />
      </Button>
      <Button variant="ghost" size="icon" aria-label="Redo" disabled={!canRedo} onClick={redo}>
        <Redo2 />
      </Button>
    </>
  );
}

export type Panel = "settings" | "run";

export function Editor({
  workflow,
  problems,
  dirty,
  panel,
  onPanelChange,
  run,
  onStart,
}: {
  workflow: Workflow;
  problems: WorkflowProblem[];
  dirty: boolean;
  panel: Panel;
  onPanelChange: (panel: Panel) => void;
  run: WorkflowRun | undefined;
  onStart: (runId: string) => void;
}) {
  const nodes = useStudio((studio) => studio.nodes);
  const edges = useStudio((studio) => studio.edges);
  const undo = useStudio((studio) => studio.undo);
  const redo = useStudio((studio) => studio.redo);
  const info = useMemo(() => ({ statuses: nodeStatuses(run), problems }), [run, problems]);
  const chosen = [...nodes, ...edges].filter((item) => item.selected);
  const node = chosen.length === 1 && nodes.find((item) => item === chosen[0]);
  const edge = chosen.length === 1 && edges.find((item) => item === chosen[0]);

  useEffect(() => {
    // On the document, because deleting the focused step leaves nothing in the editor focused.
    const onKeyDown = (event: KeyboardEvent) => {
      // Text fields have an undo of their own, and dialogs cover the editor.
      const elsewhere =
        event.target instanceof Element &&
        event.target.closest("input, textarea, [role=dialog], [role=alertdialog]");
      if (elsewhere || !(event.ctrlKey || event.metaKey)) return;
      const key = event.key.toLowerCase();
      if (key !== "z" && key !== "y") return;
      event.preventDefault();
      if (key === "y" || event.shiftKey) redo();
      else undo();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [undo, redo]);

  return (
    <NodeInfoContext value={info}>
      <div className="flex min-h-0 flex-1">
        <ReactFlowProvider>
          <Palette />
          <section aria-label="Canvas" className="min-w-0 flex-1">
            <EditorCanvas onSelect={() => onPanelChange("settings")} />
          </section>
        </ReactFlowProvider>
        <Tabs
          value={panel}
          onValueChange={(value) => onPanelChange(value as Panel)}
          className="w-80 shrink-0 gap-0 border-l xl:w-96"
        >
          <TabsList variant="line" className="w-full justify-start border-b px-2">
            <TabsTrigger value="settings">Settings</TabsTrigger>
            <TabsTrigger value="run">Run</TabsTrigger>
          </TabsList>
          <TabsContent value="settings" className="min-h-0 space-y-4 overflow-y-auto p-4">
            {node ? (
              <NodePanel
                key={node.id}
                node={node.data.node}
                projectId={workflow.project_id}
                problems={problems}
              />
            ) : edge ? (
              <EdgePanel key={edge.id} edge={edge} problems={problems} />
            ) : (
              <WorkflowPanel problems={problems} />
            )}
          </TabsContent>
          <TabsContent
            value="run"
            keepMounted
            className="min-h-0 space-y-4 overflow-y-auto p-4 data-hidden:hidden"
          >
            <RunPanel workflow={workflow} dirty={dirty} run={run} onStart={onStart} />
          </TabsContent>
        </Tabs>
      </div>
    </NodeInfoContext>
  );
}
