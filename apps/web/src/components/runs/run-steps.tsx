import { Wrench } from "lucide-react";

import { StatusLabel } from "@/components/run-status";
import type { RunStep } from "@/lib/run-events";
import { formatDuration } from "@/lib/format";

/** Model text, tool calls and failed attempts in the order they happened. */
export function RunSteps({ steps, streaming }: { steps: RunStep[]; streaming: boolean }) {
  return (
    <ol className="space-y-4">
      {steps.map((step, index) => (
        <li key={index}>
          {step.kind === "text" ? (
            <p className="text-sm leading-relaxed break-words whitespace-pre-wrap">
              {step.text}
              {streaming && !step.done && (
                <span
                  aria-hidden
                  className="ml-0.5 inline-block h-4 w-1.5 translate-y-0.5 animate-pulse bg-primary"
                />
              )}
            </p>
          ) : step.kind === "tool" ? (
            <details className="rounded-md border bg-muted/40 text-sm">
              <summary className="flex cursor-pointer items-center gap-2 px-3 py-2">
                <Wrench className="size-4 text-muted-foreground" aria-hidden />
                <span className="font-mono text-[13px]">{step.name}</span>
                <StatusLabel status={step.status ?? "running"} className="ml-auto text-xs" />
                {step.latency !== undefined && (
                  <span className="text-xs text-muted-foreground tabular-nums">
                    {formatDuration(step.latency)}
                  </span>
                )}
              </summary>
              <dl className="space-y-2 border-t px-3 py-2">
                <Payload label="Arguments" value={JSON.stringify(step.arguments, null, 2)} />
                {step.output !== undefined && <Payload label="Result" value={step.output} />}
              </dl>
            </details>
          ) : (
            <p className="text-sm text-warning">
              Attempt {step.attempt} on {step.model} failed: {step.message}
            </p>
          )}
        </li>
      ))}
    </ol>
  );
}

export function Payload({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd>
        <pre className="mt-1 max-h-64 overflow-auto font-mono text-xs break-words whitespace-pre-wrap">
          {value}
        </pre>
      </dd>
    </div>
  );
}
