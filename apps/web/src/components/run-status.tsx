import {
  Ban,
  CircleCheck,
  CircleDashed,
  CircleX,
  FlaskConical,
  Hourglass,
  LoaderCircle,
  Unplug,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { NodeStatus, RunStatus } from "@/lib/api";
import { cn } from "cn";

const STATUS = {
  queued: { label: "Queued", icon: CircleDashed, tone: "text-muted-foreground" },
  running: { label: "Running", icon: LoaderCircle, tone: "text-running" },
  waiting_approval: { label: "Waiting for approval", icon: Hourglass, tone: "text-warning" },
  waiting: { label: "Waiting", icon: Hourglass, tone: "text-warning" },
  succeeded: { label: "Succeeded", icon: CircleCheck, tone: "text-success" },
  failed: { label: "Failed", icon: CircleX, tone: "text-destructive" },
  cancelled: { label: "Cancelled", icon: Ban, tone: "text-muted-foreground" },
  interrupted: { label: "Interrupted", icon: Unplug, tone: "text-warning" },
} as const;

export function StatusLabel({
  status,
  className,
}: {
  status: RunStatus | NodeStatus;
  className?: string;
}) {
  const { label, icon: Icon, tone } = STATUS[status];
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-sm", tone, className)}>
      <Icon className={cn("size-4", status === "running" && "animate-spin")} aria-hidden />
      {label}
    </span>
  );
}

/** Mock output must never pass for a real model's answer. */
export function MockBadge() {
  return (
    <Badge variant="outline" className="border-warning/40 text-warning">
      <FlaskConical aria-hidden /> Mock
    </Badge>
  );
}
