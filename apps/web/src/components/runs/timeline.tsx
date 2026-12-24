import { Payload } from "@/components/runs/run-steps";
import type { Run } from "@/lib/api";
import { formatCost, formatDuration, formatNumber } from "@/lib/format";
import { cn } from "cn";

type Span = {
  id: string;
  kind: "model" | "tool";
  name: string;
  failed: boolean;
  start: number;
  duration: number;
  detail: [string, string][];
};

function toSpans(run: Run): Span[] {
  const models: Span[] = run.model_invocations.map((call) => ({
    id: call.id,
    kind: "model",
    name: call.model,
    failed: call.status === "failed",
    start: Date.parse(call.started_at),
    duration: call.latency_ms,
    detail: [
      ["Provider", call.provider_kind],
      ["Attempt", String(call.attempt)],
      [
        "Tokens",
        `${formatNumber(call.input_tokens)} in, ${formatNumber(call.output_tokens)} out` +
          (call.cached_input_tokens ? `, ${formatNumber(call.cached_input_tokens)} cached` : ""),
      ],
      ["Cost", formatCost(call.cost_usd)],
      ...(call.stop_reason ? [["Stopped because", call.stop_reason] as [string, string]] : []),
      ...(call.error_message ? [["Error", call.error_message] as [string, string]] : []),
    ],
  }));
  const tools: Span[] = run.tool_executions.map((call) => ({
    id: call.id,
    kind: "tool",
    name: call.tool_name,
    failed: call.status === "failed",
    start: Date.parse(call.started_at),
    duration: call.latency_ms,
    detail: [
      ["Arguments", JSON.stringify(call.arguments, null, 2)],
      ["Result", call.output],
    ],
  }));
  return [...models, ...tools].sort((a, b) => a.start - b.start);
}

export function Timeline({ run }: { run: Run }) {
  const spans = toSpans(run);
  if (spans.length === 0)
    return <p className="text-sm text-muted-foreground">No model or tool was called.</p>;
  const start = Math.min(...spans.map((s) => s.start));
  const total = Math.max(1, ...spans.map((s) => s.start + s.duration - start));
  return (
    <ol className="divide-y rounded-lg border">
      {spans.map((span) => (
        <li key={span.id}>
          <details>
            <summary className="grid cursor-pointer grid-cols-[1fr_5rem] items-center gap-x-4 gap-y-2 sm:grid-cols-[14rem_1fr_5rem] px-4 py-2.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
              <span className="min-w-0">
                <span className="block truncate font-mono text-[13px]">{span.name}</span>
                <span className={cn("text-xs text-muted-foreground", span.failed && "text-destructive")}>
                  {span.kind === "model" ? "Model call" : "Tool call"}
                  {span.failed && " failed"}
                </span>
              </span>
              <span className="relative order-last col-span-full h-2 rounded-full bg-muted sm:order-none sm:col-span-1" aria-hidden>
                <span
                  className={cn(
                    "absolute inset-y-0 min-w-1 rounded-full",
                    span.failed
                      ? "bg-destructive"
                      : span.kind === "model"
                        ? "bg-primary"
                        : "bg-running",
                  )}
                  style={{
                    left: `${Math.min(99, ((span.start - start) / total) * 100)}%`,
                    width: `${(span.duration / total) * 100}%`,
                  }}
                />
              </span>
              <span className="text-right tabular-nums">{formatDuration(span.duration)}</span>
            </summary>
            <dl className="grid gap-3 border-t bg-muted/30 px-4 py-3 sm:grid-cols-2">
              {span.detail.map(([label, value]) => (
                <Payload key={label} label={label} value={value} />
              ))}
            </dl>
          </details>
        </li>
      ))}
    </ol>
  );
}
