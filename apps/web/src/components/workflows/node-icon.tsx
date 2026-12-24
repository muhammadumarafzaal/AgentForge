import {
  Bot,
  CircleStop,
  GitFork,
  Library,
  Merge,
  MessageSquareText,
  Play,
  Server,
  ShieldCheck,
  Signpost,
  Split,
  Variable,
  Wrench,
  type LucideIcon,
} from "lucide-react";

import type { NodeType } from "@/lib/workflow";

const ICONS: Record<NodeType, LucideIcon> = {
  start: Play,
  end: CircleStop,
  agent: Bot,
  llm: MessageSquareText,
  tool: Wrench,
  human_approval: ShieldCheck,
  condition: Split,
  router: Signpost,
  parallel: GitFork,
  join: Merge,
  transform: Variable,
  mcp_tool: Server,
  retriever: Library,
};

export function NodeIcon({ type, className }: { type: NodeType; className?: string }) {
  const Icon = ICONS[type];
  return <Icon className={className ?? "size-4"} aria-hidden />;
}
