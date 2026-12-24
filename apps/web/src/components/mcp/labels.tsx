import {
  Ban,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  CircleX,
  LoaderCircle,
  ShieldCheck,
  Unplug,
  type LucideIcon,
} from "lucide-react";

import type { ApprovalPolicy, McpServer, McpToolSummary } from "@/lib/mcp";
import { cn } from "cn";

function Label({
  icon: Icon,
  tone,
  spin,
  children,
}: {
  icon: LucideIcon;
  tone: string;
  spin?: boolean;
  children: string;
}) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-sm whitespace-nowrap", tone)}>
      <Icon className={cn("size-4", spin && "animate-spin")} aria-hidden /> {children}
    </span>
  );
}

const MUTED = "text-muted-foreground";

export function ServerHealth({ server }: { server: McpServer }) {
  if (server.checking) return <Label icon={LoaderCircle} tone="text-running" spin>Checking</Label>;
  if (!server.enabled) return <Label icon={Ban} tone={MUTED}>Disabled</Label>;
  if (server.health === "healthy")
    return <Label icon={CircleCheck} tone="text-success">Connected</Label>;
  if (server.health === "unhealthy")
    return <Label icon={CircleX} tone="text-destructive">Connection failed</Label>;
  return <Label icon={CircleDashed} tone={MUTED}>Not checked</Label>;
}

export function ToolState({ tool }: { tool: McpToolSummary }) {
  if (tool.stale) return <Label icon={Unplug} tone={MUTED}>No longer offered</Label>;
  if (tool.changed) return <Label icon={CircleAlert} tone="text-warning">Changed, review again</Label>;
  if (tool.enabled) return <Label icon={CircleCheck} tone="text-success">Enabled</Label>;
  return <Label icon={CircleDashed} tone={MUTED}>Disabled</Label>;
}

export const POLICIES: Record<ApprovalPolicy, string> = {
  allow: "Runs without asking",
  require_approval: "Needs approval",
  deny: "Denied",
};

export function PolicyLabel({ policy }: { policy: ApprovalPolicy }) {
  const icon = { allow: CircleCheck, require_approval: ShieldCheck, deny: Ban }[policy];
  return <Label icon={icon} tone={MUTED}>{POLICIES[policy]}</Label>;
}
