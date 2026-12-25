"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Ban, CircleCheck, FilePlus, FilePen, Hourglass, TimerOff } from "lucide-react";
import Link from "next/link";
import { useRef, type ReactNode } from "react";

import { ConfigChanges } from "@/components/agents/config-changes";
import { ErrorState, ListSkeleton } from "@/components/states";
import { StatusText } from "@/components/status-text";
import { Button } from "@/components/ui/button";
import { StaticCanvas } from "@/components/workflows/canvas";
import { Outline } from "@/components/workflows/outline";
import {
  proposalKey,
  useProposal,
  withNames,
  workflowChanges,
  type Proposal,
} from "@/lib/assistant";
import { api, errorMessage, type AgentConfig, type WorkflowDefinition } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useSession } from "@/lib/session";
import { cn } from "cn";

const KINDS: Record<Proposal["kind"], { title: string; confirm: string; path: string }> = {
  create_agent: { title: "New agent", confirm: "Confirm and create", path: "agents" },
  save_agent_version: {
    title: "New version of an agent",
    confirm: "Confirm and save",
    path: "agents",
  },
  create_workflow: { title: "New workflow", confirm: "Confirm and create", path: "workflows" },
  save_workflow_version: {
    title: "New version of a workflow",
    confirm: "Confirm and save",
    path: "workflows",
  },
};

function State({ status }: { status: Proposal["status"] }) {
  switch (status) {
    case "pending":
      return (
        <StatusText icon={Hourglass} tone="warning">
          Waiting for you
        </StatusText>
      );
    case "confirmed":
      return (
        <StatusText icon={CircleCheck} tone="success">
          Confirmed
        </StatusText>
      );
    case "dismissed":
      return (
        <StatusText icon={Ban} tone="muted">
          Dismissed
        </StatusText>
      );
    case "expired":
      return (
        <StatusText icon={TimerOff} tone="muted">
          Expired
        </StatusText>
      );
  }
}

/** The settings that matter most. The complete configuration is one click away. */
function AgentSummary({ config, names }: { config: AgentConfig; names: Proposal["names"] }) {
  const { primary, fallbacks } = config.model;
  const model = (ref: typeof primary) =>
    `${ref.model} on ${names[ref.provider_id] ?? "an unknown provider"}`;
  const rows: [string, string[]][] = [
    ["Model", [model(primary)]],
    ["Fallback models", fallbacks.map(model)],
    ["Tools", [...config.tools, ...withNames(config.mcp_tools, names)]],
    ["Knowledge bases", withNames(config.knowledge?.knowledge_base_ids ?? [], names)],
  ];
  return (
    <dl className="space-y-3 text-sm">
      {rows
        .filter(([, values]) => values.length > 0)
        .map(([label, values]) => (
          <div key={label}>
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="break-words">{values.join(", ")}</dd>
          </div>
        ))}
      <div>
        <dt className="text-xs text-muted-foreground">System prompt</dt>
        <dd className="mt-1 max-h-72 overflow-y-auto rounded-md border bg-muted/40 p-3 leading-relaxed break-words whitespace-pre-wrap">
          {config.system_prompt || "Empty"}
        </dd>
      </div>
    </dl>
  );
}

const STEP_CHANGES = { added: "Added", removed: "Removed", changed: "Changed" };

function WorkflowDiff({
  before,
  after,
}: {
  before: WorkflowDefinition;
  after: WorkflowDefinition;
}) {
  const changes = workflowChanges(before, after);
  const edges = [
    ...changes.added.map((edge) => ["Added", edge]),
    ...changes.removed.map((edge) => ["Removed", edge]),
  ];
  const settings = (items: typeof changes.limits) => (
    <dl className="mt-1.5 space-y-2 text-xs">
      {items.map((change) => (
        <div key={change.path}>
          <dt className="font-mono text-muted-foreground">{change.path}</dt>
          <dd className="font-mono break-words whitespace-pre-wrap">
            <span className="block">
              <span className="font-sans text-muted-foreground">Before: </span>
              {change.before}
            </span>
            <span className="block">
              <span className="font-sans text-muted-foreground">Proposed: </span>
              {change.after}
            </span>
          </dd>
        </div>
      ))}
    </dl>
  );
  if (changes.otherOnly)
    return (
      <p className="text-sm text-muted-foreground">Only the arrangement of the steps changes.</p>
    );
  return (
    <div className="space-y-4 text-sm">
      {changes.steps.length > 0 && (
        <div>
          <h4 className="mb-1.5 text-xs text-muted-foreground">Steps</h4>
          <ul className="divide-y rounded-lg border">
            {changes.steps.map((step) => (
              <li key={step.id} className="px-3 py-2">
                <span className="text-muted-foreground">{STEP_CHANGES[step.kind]}:</span>{" "}
                <span className="font-medium">{step.name}</span>
                {step.settings.length > 0 && settings(step.settings)}
              </li>
            ))}
          </ul>
        </div>
      )}
      {edges.length > 0 && (
        <div>
          <h4 className="mb-1.5 text-xs text-muted-foreground">Connections</h4>
          <ul className="divide-y rounded-lg border">
            {edges.map(([kind, edge]) => (
              <li key={`${kind} ${edge}`} className="px-3 py-2 break-words">
                <span className="text-muted-foreground">{kind}:</span> {edge}
              </li>
            ))}
          </ul>
        </div>
      )}
      {changes.limits.length > 0 && (
        <div>
          <h4 className="text-xs text-muted-foreground">Limits</h4>
          {settings(changes.limits)}
        </div>
      )}
    </div>
  );
}

function WorkflowPreview({ definition }: { definition: WorkflowDefinition }) {
  return (
    <>
      <div className="hidden h-80 overflow-hidden rounded-lg border lg:block">
        <StaticCanvas definition={definition} />
      </div>
      <div className="lg:hidden">
        <Outline definition={definition} />
      </div>
    </>
  );
}

function More({ label, children }: { label: string; children: ReactNode }) {
  return (
    <details className="text-sm">
      <summary className="cursor-pointer text-muted-foreground hover:text-foreground">
        {label}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}

function Changes({ proposal }: { proposal: Proposal }) {
  const { names, base_version } = proposal;
  if (proposal.kind === "create_agent")
    return <AgentSummary config={proposal.after as unknown as AgentConfig} names={names} />;
  if (proposal.kind === "save_agent_version")
    return (
      <ConfigChanges
        before={{
          label: `Version ${base_version}`,
          config: withNames(proposal.before as unknown as AgentConfig, names),
        }}
        after={{
          label: "Proposed",
          config: withNames(proposal.after as unknown as AgentConfig, names),
        }}
      />
    );
  const after = proposal.after as unknown as WorkflowDefinition;
  if (!proposal.before) return <WorkflowPreview definition={after} />;
  return (
    <div className="space-y-4">
      <WorkflowDiff
        before={withNames(proposal.before as unknown as WorkflowDefinition, names)}
        after={withNames(after, names)}
      />
      <More label="Show the proposed workflow">
        <WorkflowPreview definition={after} />
      </More>
    </div>
  );
}

/** A drafted change. Only the buttons here, pressed by its owner, settle it. */
export function ProposalCard({ id }: { id: string }) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const proposal = useProposal(id);
  const card = useRef<HTMLElement>(null);
  const settle = useMutation({
    mutationFn: (request: { action: "confirm" | "dismiss"; digest: string }) =>
      api.post<Proposal>(
        `/assistant/proposals/${id}/${request.action}`,
        request.action === "confirm" ? { digest: request.digest } : undefined,
      ),
    onSuccess: (settled) => {
      queryClient.setQueryData(proposalKey(id), settled);
      // The buttons are gone, and the keyboard must not start again at the top of the page.
      card.current?.focus();
      if (settled.status === "confirmed")
        for (const key of [KINDS[settled.kind].path, "overview"])
          void queryClient.invalidateQueries({ queryKey: [key] });
    },
    // It may have expired or been settled in another window.
    onError: () => void queryClient.invalidateQueries({ queryKey: proposalKey(id) }),
  });
  if (proposal.error)
    return (
      <div className="rounded-lg border">
        <ErrorState
          title="This proposal could not be loaded"
          error={proposal.error}
          onRetry={() => void proposal.refetch()}
        />
      </div>
    );
  if (!proposal.data) return <ListSkeleton rows={2} />;
  const data = proposal.data;
  const kind = KINDS[data.kind];
  const Icon = data.target_id ? FilePen : FilePlus;
  const pending = data.status === "pending";
  return (
    <section
      ref={card}
      tabIndex={-1}
      aria-labelledby={`proposal-${id}`}
      className={cn(
        "rounded-lg border bg-card outline-none focus-visible:ring-2 focus-visible:ring-ring",
        pending && "border-primary/50",
      )}
    >
      <header className="flex flex-wrap items-start gap-x-3 gap-y-1 border-b px-4 py-3">
        <Icon className="mt-0.5 size-4 text-primary" aria-hidden />
        <div className="min-w-0 flex-1">
          <h3 id={`proposal-${id}`} className="text-sm font-medium break-words">
            {kind.title}: {data.name}
          </h3>
          <p className="text-xs text-muted-foreground">
            {data.project_name && `Project ${data.project_name}. `}
            {pending
              ? `Nothing has changed yet. Expires ${formatDate(data.expires_at)}.`
              : data.decided_at && formatDate(data.decided_at)}
          </p>
        </div>
        <span role="status">
          <State status={data.status} />
        </span>
      </header>
      <div className="space-y-4 p-4">
        {[data.description, data.note].filter(Boolean).map((text) => (
          <p key={text} className="text-sm break-words whitespace-pre-wrap">
            {text}
          </p>
        ))}
        <Changes proposal={data} />
        <More label="Show everything that will be saved">
          <pre className="max-h-96 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs break-words whitespace-pre-wrap">
            {JSON.stringify(data.after, null, 2)}
          </pre>
        </More>
        {data.used_restricted && pending && (
          <p role="note" className="rounded-md border border-warning/40 p-3 text-sm">
            This conversation read documents that not everyone may read. Everyone in the project
            can see what you confirm, so check that it does not repeat them.
          </p>
        )}
        {settle.error && (
          <p role="alert" className="text-sm text-destructive">
            {errorMessage(settle.error)}
          </p>
        )}
        {pending && (
          <div className="flex flex-wrap items-center gap-2">
            {can("agents:write") ? (
              <Button
                disabled={settle.isPending}
                onClick={() => settle.mutate({ action: "confirm", digest: data.digest })}
              >
                {kind.confirm}
              </Button>
            ) : (
              <p className="text-sm text-muted-foreground">Your role cannot confirm this.</p>
            )}
            <Button
              variant="outline"
              disabled={settle.isPending}
              onClick={() => settle.mutate({ action: "dismiss", digest: data.digest })}
            >
              Dismiss
            </Button>
          </div>
        )}
        {data.resource_id && (
          <Link
            href={`/${kind.path}/${data.resource_id}`}
            className="inline-block text-sm font-medium text-primary underline-offset-4 hover:underline"
          >
            Open {data.name}
          </Link>
        )}
      </div>
    </section>
  );
}
