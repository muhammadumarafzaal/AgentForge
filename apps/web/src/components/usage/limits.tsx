import { CircleAlert, CircleCheck, CircleX } from "lucide-react";

import { StatusText } from "@/components/status-text";
import { formatAmount, formatReset, level, LIMITS, type Level, type UsageLimit } from "@/lib/usage";
import { cn } from "cn";

const LEVELS = {
  ok: { icon: CircleCheck, tone: "success", word: "Within the limit", bar: "bg-primary" },
  warning: { icon: CircleAlert, tone: "warning", word: "Nearly used up", bar: "bg-warning" },
  reached: { icon: CircleX, tone: "danger", word: "Limit reached", bar: "bg-destructive" },
} as const satisfies Record<Level, object>;

function LimitRow({ limit }: { limit: UsageLimit }) {
  const label = LIMITS[limit.name].used;
  const { icon, tone, word, bar } = LEVELS[level(limit.percent)];
  const used = formatAmount(limit.name, limit.used);
  const notes = [
    limit.limit === null
      ? "No limit"
      : limit.limit === limit.plan_limit
        ? "Limit of the plan"
        : "Limit of your organization",
    limit.resets_at && `starts again ${formatReset(limit.resets_at)}`,
  ].filter(Boolean);
  return (
    <li className="space-y-2 px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="text-sm font-medium">{label}</h3>
        <p className="text-sm tabular-nums">
          {limit.limit === null ? used : `${used} of ${formatAmount(limit.name, limit.limit)}`}
        </p>
      </div>
      {limit.percent !== null && (
        <div
          role="meter"
          aria-label={label}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.min(limit.percent, 100)}
          aria-valuetext={`${limit.percent} percent, ${word}`}
          className="h-1.5 overflow-hidden rounded-full bg-muted"
        >
          <div
            className={cn("h-full rounded-full", bar)}
            style={{ width: `${Math.min(limit.percent, 100)}%` }}
          />
        </div>
      )}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <p className="text-xs text-muted-foreground">{notes.join(" · ")}</p>
        {limit.limit !== null && (
          <StatusText icon={icon} tone={tone}>
            {word}
          </StatusText>
        )}
      </div>
    </li>
  );
}

export function Limits({ limits }: { limits: UsageLimit[] }) {
  return (
    <ul className="divide-y rounded-lg border">
      {limits.map((limit) => (
        <LimitRow key={limit.name} limit={limit} />
      ))}
    </ul>
  );
}
