"use client";

import { createContext, useContext } from "react";
import { useStore } from "zustand";

import type { NodeStatus, WorkflowProblem } from "@/lib/api";
import type { Studio, StudioStore } from "@/lib/workflow-store";

export const StudioContext = createContext<StudioStore | null>(null);

function useStudioStore(): StudioStore {
  const store = useContext(StudioContext);
  if (!store) throw new Error("useStudio must be used inside a StudioContext");
  return store;
}

export const useStudio = <T,>(selector: (studio: Studio) => T): T =>
  useStore(useStudioStore(), selector);

/** What the canvas shows about a node besides its settings. */
export const NodeInfoContext = createContext<{
  statuses: Map<string, NodeStatus>;
  problems: WorkflowProblem[];
}>({ statuses: new Map(), problems: [] });
