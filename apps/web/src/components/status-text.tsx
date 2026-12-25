import type { LucideIcon } from "lucide-react";

import { cn } from "cn";

const TONES = {
  success: "text-success",
  warning: "text-warning",
  danger: "text-destructive",
  running: "text-running",
  muted: "text-muted-foreground",
};

/** A state, always as an icon and a word. */
export function StatusText({
  icon: Icon,
  tone,
  children,
}: {
  icon: LucideIcon;
  tone: keyof typeof TONES;
  children: string;
}) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-sm whitespace-nowrap", TONES[tone])}>
      <Icon className="size-4" aria-hidden /> {children}
    </span>
  );
}
