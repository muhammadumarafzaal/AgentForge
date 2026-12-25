import { CircleCheck, CircleDashed, CircleX, LoaderCircle } from "lucide-react";

import type { DocumentStatus } from "@/lib/knowledge";
import { cn } from "cn";

const STATUS = {
  pending: { label: "Waiting", icon: CircleDashed, tone: "text-muted-foreground" },
  processing: { label: "Processing", icon: LoaderCircle, tone: "text-running" },
  ready: { label: "Ready", icon: CircleCheck, tone: "text-success" },
  failed: { label: "Failed", icon: CircleX, tone: "text-destructive" },
} as const;

export function DocumentStatusLabel({ status }: { status: DocumentStatus }) {
  const { label, icon: Icon, tone } = STATUS[status];
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-sm whitespace-nowrap", tone)}>
      <Icon className={cn("size-4", status === "processing" && "animate-spin")} aria-hidden />
      {label}
    </span>
  );
}
