"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Picker } from "@/components/picker";
import { ErrorState, ListSkeleton } from "@/components/states";
import { Label } from "@/components/ui/label";
import { diffConfigs } from "@/lib/agent-form";
import { api, type AgentVersion, type Page } from "@/lib/api";
import { formatDate } from "@/lib/format";

export function Versions({ agentId }: { agentId: string }) {
  const versions = useQuery({
    queryKey: ["agents", agentId, "versions"],
    queryFn: () => api.get<Page<AgentVersion>>(`/agents/${agentId}/versions?limit=100`),
  });
  const [selected, setSelected] = useState<{ from?: string; to?: string }>({});
  if (versions.error)
    return <ErrorState error={versions.error} onRetry={() => void versions.refetch()} />;
  if (!versions.data) return <ListSkeleton />;

  const items = versions.data.items;
  const to = items.find((v) => v.id === selected.to) ?? items[0];
  const from = items.find((v) => v.id === selected.from) ?? items[1];
  const options = items.map((v) => ({ value: v.id, label: `Version ${v.number}` }));
  const changes = from ? diffConfigs(from.config, to.config) : [];

  return (
    <div className="grid gap-8 lg:grid-cols-[18rem_1fr]">
      <ol className="divide-y self-start rounded-lg border">
        {items.map((version, index) => (
          <li key={version.id} className="px-4 py-3 text-sm">
            <span className="font-medium">Version {version.number}</span>
            {index === 0 && <span className="ml-2 text-xs text-muted-foreground">Latest</span>}
            {version.note && <p className="text-muted-foreground">{version.note}</p>}
            <p className="text-xs text-muted-foreground">{formatDate(version.created_at)}</p>
          </li>
        ))}
      </ol>
      <section aria-labelledby="compare">
        <h2 id="compare" className="font-medium">
          Compare versions
        </h2>
        {!from ? (
          <p className="mt-2 text-sm text-muted-foreground">
            Save a second version to compare them.
          </p>
        ) : (
          <>
            <div className="mt-3 flex flex-wrap items-end gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="from">From</Label>
                <Picker
                  id="from"
                  className="w-36"
                  value={from.id}
                  onChange={(id) => setSelected({ ...selected, from: id })}
                  options={options}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="to">To</Label>
                <Picker
                  id="to"
                  className="w-36"
                  value={to.id}
                  onChange={(id) => setSelected({ ...selected, to: id })}
                  options={options}
                />
              </div>
            </div>
            {changes.length === 0 ? (
              <p className="mt-4 text-sm text-muted-foreground">
                These versions have the same configuration.
              </p>
            ) : (
              <ul className="mt-4 space-y-4">
                {changes.map((change) => (
                  <li key={change.path} className="rounded-lg border text-sm">
                    <p className="border-b px-3 py-2 font-mono text-xs">{change.path}</p>
                    <div className="grid divide-y sm:grid-cols-2 sm:divide-x sm:divide-y-0">
                      {[
                        [`Version ${from.number}`, change.before],
                        [`Version ${to.number}`, change.after],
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
            )}
          </>
        )}
      </section>
    </div>
  );
}
