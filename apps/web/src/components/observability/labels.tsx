import {
  Bot,
  Boxes,
  Brain,
  CircleX,
  Clock,
  Library,
  ListTree,
  MessageSquareText,
  Server,
  ShieldCheck,
  TriangleAlert,
  Workflow,
  Wrench,
  type LucideIcon,
} from "lucide-react";

import { StatusLabel } from "@/components/run-status";
import { StatusText } from "@/components/status-text";
import type { SpanKind, SpanStatus } from "@/lib/observability";

export const SPAN_KINDS: Record<SpanKind, { label: string; icon: LucideIcon }> = {
  workflow: { label: "Workflow run", icon: Workflow },
  agent: { label: "Agent run", icon: Bot },
  step: { label: "Workflow step", icon: ListTree },
  model: { label: "Model call", icon: MessageSquareText },
  tool: { label: "Tool call", icon: Wrench },
  mcp: { label: "MCP request", icon: Server },
  retrieval: { label: "Search in documents", icon: Library },
  embedding: { label: "Embedding call", icon: Boxes },
  memory: { label: "Memory", icon: Brain },
  approval: { label: "Approval", icon: ShieldCheck },
  lost: { label: "Not recorded", icon: TriangleAlert },
};

export function SpanStatusLabel({ status }: { status: SpanStatus }) {
  if (status === "rejected")
    return (
      <StatusText icon={CircleX} tone="danger">
        Rejected
      </StatusText>
    );
  if (status === "expired")
    return (
      <StatusText icon={Clock} tone="muted">
        Expired
      </StatusText>
    );
  return (
    <StatusLabel status={status === "ok" ? "succeeded" : status === "error" ? "failed" : status} />
  );
}
