"use client";

import { useQuery } from "@tanstack/react-query";
import { Check } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Picker } from "@/components/picker";
import { DailyRunsChart } from "@/components/runs/daily-runs-chart";
import { RunTable } from "@/components/runs/run-table";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { api, type Overview, type Provider } from "@/lib/api";
import { formatCompact, formatCost, formatDuration, formatNumber } from "@/lib/format";
import { useSession } from "@/lib/session";
import { cn } from "cn";

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="bg-card p-4">
      <dt className="text-sm text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-2xl font-semibold tracking-tight">{value}</dd>
      {note && <dd className="mt-0.5 text-xs text-muted-foreground">{note}</dd>}
    </div>
  );
}

function GettingStarted({ overview }: { overview: Overview }) {
  const providers = useQuery({
    queryKey: ["providers"],
    queryFn: () => api.get<Provider[]>("/providers"),
  });
  const steps = [
    {
      done: overview.projects > 0,
      href: "/projects",
      title: "Create a project",
      text: "Projects group the agents that belong together.",
    },
    {
      done: Boolean(providers.data?.length),
      href: "/integrations",
      title: "Connect a model provider",
      text: "Add an API key, or use the mock provider to explore without one.",
    },
    {
      done: overview.agents > 0,
      href: "/agents/new",
      title: "Create an agent",
      text: "Give it instructions, a model and tools.",
    },
    {
      done: false,
      href: "/agents",
      title: "Run it",
      text: "Watch the response stream in and inspect every step.",
    },
  ];
  const current = steps.findIndex((step) => !step.done);
  return (
    <section aria-labelledby="start" className="rounded-lg border bg-card">
      <h2 id="start" className="border-b px-5 py-4 font-medium">
        Run your first agent
      </h2>
      <ol className="divide-y">
        {steps.map((step, index) => (
          <li key={step.title}>
            <Link
              href={step.href}
              className="flex items-center gap-4 px-5 py-4 outline-none hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
            >
              <span
                className={cn(
                  "grid size-7 shrink-0 place-items-center rounded-full border text-sm",
                  step.done && "border-transparent bg-secondary text-success",
                  index === current && "border-primary text-primary",
                )}
              >
                {step.done ? <Check className="size-4" aria-label="Done" /> : index + 1}
              </span>
              <span>
                <span className={cn("block text-sm font-medium", step.done && "text-muted-foreground")}>
                  {step.title}
                </span>
                <span className="block text-sm text-muted-foreground">{step.text}</span>
              </span>
            </Link>
          </li>
        ))}
      </ol>
    </section>
  );
}

export default function OverviewPage() {
  const { organization } = useSession();
  const [days, setDays] = useState("7");
  const { timeZone: timezone } = Intl.DateTimeFormat().resolvedOptions();
  const overview = useQuery({
    queryKey: ["overview", days, timezone],
    queryFn: () => api.get<Overview>(`/overview?${new URLSearchParams({ days, timezone })}`),
    placeholderData: (previous) => previous,
  });
  const data = overview.data;
  const finished = data ? data.succeeded + data.failed : 0;
  const isNew = data && data.runs === 0 && data.recent_runs.length === 0;

  return (
    <>
      <PageHeader
        title="Overview"
        description={organization.organization_name}
        actions={
          !isNew && (
            <Picker
              aria-label="Period"
              className="w-36"
              value={days}
              onChange={setDays}
              options={[
                { value: "7", label: "Last 7 days" },
                { value: "30", label: "Last 30 days" },
                { value: "90", label: "Last 90 days" },
              ]}
            />
          )
        }
      />
      {overview.error ? (
        <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />
      ) : !data ? (
        <ListSkeleton />
      ) : isNew ? (
        <GettingStarted overview={data} />
      ) : (
        <div className="space-y-8">
          <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border lg:grid-cols-4">
            <Stat
              label="Runs"
              value={formatNumber(data.runs)}
              note={`${formatNumber(data.agents)} active ${data.agents === 1 ? "agent" : "agents"}`}
            />
            <Stat
              label="Success rate"
              value={finished ? `${Math.round((data.succeeded / finished) * 100)}%` : "–"}
              note={`${formatNumber(data.failed)} failed`}
            />
            <Stat
              label="Average duration"
              value={formatDuration(data.average_duration_ms)}
              note="Successful runs"
            />
            <Stat
              label="Estimated cost"
              value={formatCost(data.cost_usd)}
              note={
                data.unpriced_runs
                  ? `Excludes ${data.unpriced_runs} runs without a price`
                  : `${formatCompact(data.input_tokens + data.output_tokens)} tokens`
              }
            />
          </dl>
          <DailyRunsChart daily={data.daily} />
          {data.recent_failures.length > 0 && (
            <section aria-labelledby="failures">
              <h2 id="failures" className="mb-3 font-medium">
                Recent failures
              </h2>
              <ul className="divide-y rounded-lg border">
                {data.recent_failures.map((run) => (
                  <li key={run.id}>
                    <Link
                      href={`/runs/${run.id}`}
                      className="flex flex-wrap items-baseline gap-x-3 px-4 py-2.5 text-sm outline-none hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
                    >
                      <span className="font-medium">{run.agent_name}</span>
                      <span className="text-destructive">{run.error_message}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          )}
          <section aria-labelledby="recent">
            <h2 id="recent" className="mb-3 font-medium">
              Recent runs
            </h2>
            <RunTable runs={data.recent_runs} />
          </section>
        </div>
      )}
    </>
  );
}
