import { diffConfigs } from "@/lib/agent-form";
import type { AgentConfig } from "@/lib/api";
import { cn } from "cn";

type Side = { label: string; config: AgentConfig };

/** The settings that differ between two versions, next to each other. */
export function ConfigChanges({
  before,
  after,
  className,
}: {
  before: Side;
  after: Side;
  className?: string;
}) {
  const changes = diffConfigs(before.config, after.config);
  if (changes.length === 0)
    return (
      <p className={cn("text-sm text-muted-foreground", className)}>
        These versions have the same configuration.
      </p>
    );
  return (
    <ul className={cn("space-y-4", className)}>
      {changes.map((change) => (
        <li key={change.path} className="rounded-lg border text-sm">
          <p className="border-b px-3 py-2 font-mono text-xs">{change.path}</p>
          <div className="grid divide-y sm:grid-cols-2 sm:divide-x sm:divide-y-0">
            {[
              [before.label, change.before],
              [after.label, change.after],
            ].map(([label, value], index) => (
              <div key={index} className="p-3">
                <p className="text-xs text-muted-foreground">{label}</p>
                <pre className="mt-1 max-h-64 overflow-auto font-mono text-xs break-words whitespace-pre-wrap">
                  {value}
                </pre>
              </div>
            ))}
          </div>
        </li>
      ))}
    </ul>
  );
}
