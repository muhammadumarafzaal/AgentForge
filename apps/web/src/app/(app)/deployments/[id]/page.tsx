"use client";

import { useMutation } from "@tanstack/react-query";
import { Activity, Pause, Play, Rocket } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { ApiKeys } from "@/components/deployments/api-keys";
import { CallExamples } from "@/components/deployments/call-examples";
import { DeploymentSettings } from "@/components/deployments/deployment-settings";
import { DeploymentStatus } from "@/components/deployments/deployment-status";
import { GoLive, Revisions } from "@/components/deployments/revisions";
import { Webhooks } from "@/components/deployments/webhooks";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { RunTable } from "@/components/runs/run-table";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { WorkflowRuns } from "@/components/workflows/workflow-runs";
import { api, errorMessage } from "@/lib/api";
import {
  targetOf,
  useDeployment,
  useDeploymentRuns,
  useInvalidate,
  type Deployment,
} from "@/lib/deployments";
import { formatRelative } from "@/lib/format";
import { useSession } from "@/lib/session";

function Actions({ deployment }: { deployment: Deployment }) {
  const invalidate = useInvalidate("deployments");
  const [dialog, setDialog] = useState<"version" | "settings" | null>(null);
  const active = deployment.status === "active";
  const toggle = useMutation({
    mutationFn: () =>
      api.patch(`/deployments/${deployment.id}`, { status: active ? "paused" : "active" }),
    onSuccess: () => invalidate(),
    onError: (error) => void toast.error(errorMessage(error)),
  });
  return (
    <div className="mb-6 flex flex-wrap gap-2">
      <Button size="sm" onClick={() => setDialog("version")}>
        <Rocket aria-hidden /> Deploy another version
      </Button>
      <Button
        variant="outline"
        size="sm"
        disabled={toggle.isPending}
        onClick={() => toggle.mutate()}
      >
        {active ? <Pause aria-hidden /> : <Play aria-hidden />}
        {active ? "Pause" : "Resume"}
      </Button>
      <Button variant="outline" size="sm" onClick={() => setDialog("settings")}>
        Edit
      </Button>
      {dialog === "version" && <GoLive deployment={deployment} onClose={() => setDialog(null)} />}
      {dialog === "settings" && (
        <DeploymentSettings deployment={deployment} onClose={() => setDialog(null)} />
      )}
    </div>
  );
}

function Facts({ deployment }: { deployment: Deployment }) {
  const { live } = deployment;
  const { kind, id } = targetOf(deployment);
  const facts: [string, ReactNode][] = [
    ["Status", <DeploymentStatus key="status" status={deployment.status} />],
    [
      kind === "agent" ? "Agent" : "Workflow",
      <Link key="target" href={`/${kind}s/${id}`} className="hover:underline">
        {deployment.target_name}
      </Link>,
    ],
    ["Live version", `Version ${live.version}, revision ${live.number}`],
    ["Live since", formatRelative(live.created_at)],
    ["Limit", `${deployment.requests_per_minute} calls per minute`],
  ];
  return (
    <dl className="mb-8 grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border lg:grid-cols-5">
      {facts.map(([label, value], index) => (
        <div
          key={label}
          className={`bg-card px-4 py-3 ${index === facts.length - 1 ? "col-span-2 lg:col-span-1" : ""}`}
        >
          <dt className="text-xs text-muted-foreground">{label}</dt>
          <dd className="mt-1 text-sm break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

const noCalls = (
  <EmptyState icon={Activity} title="No calls yet">
    Calls appear here as soon as a program makes one.
  </EmptyState>
);

function AgentCalls({ deploymentId }: { deploymentId: string }) {
  const [offset, setOffset] = useState(0);
  const runs = useDeploymentRuns(deploymentId, offset, PAGE_SIZE);
  if (runs.error) return <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />;
  if (!runs.data) return <ListSkeleton />;
  if (runs.data.items.length === 0) return noCalls;
  return (
    <>
      <RunTable runs={runs.data.items} />
      <Pagination offset={offset} total={runs.data.total} onChange={setOffset} />
    </>
  );
}

function DeploymentDetail() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { can } = useSession();
  const deployment = useDeployment(id);
  const requested = useSearchParams().get("tab");
  if (deployment.error)
    return <ErrorState error={deployment.error} onRetry={() => void deployment.refetch()} />;
  if (!deployment.data) return <ListSkeleton />;

  const tabs = [
    { value: "call", label: "Call it", content: <CallExamples deployment={deployment.data} /> },
    {
      value: "revisions",
      label: "Revisions",
      content: <Revisions deployment={deployment.data} />,
    },
    ...(can("api_access:manage")
      ? [
          { value: "keys", label: "API keys", content: <ApiKeys deployment={deployment.data} /> },
          {
            value: "webhooks",
            label: "Webhooks",
            content: <Webhooks deployment={deployment.data} />,
          },
        ]
      : []),
    {
      value: "logs",
      label: "Logs",
      content: deployment.data.workflow_id ? (
        <WorkflowRuns filter={`deployment_id=${id}`} empty={noCalls} />
      ) : (
        <AgentCalls deploymentId={id} />
      ),
    },
  ];
  const tab = tabs.find(({ value }) => value === requested)?.value ?? "call";
  return (
    <>
      <Link href="/deployments" className="text-sm text-muted-foreground hover:text-foreground">
        Deployments
      </Link>
      <PageHeader
        title={deployment.data.name}
        description={<span className="font-mono text-xs">{deployment.data.slug}</span>}
      />
      {can("deployments:write") && <Actions deployment={deployment.data} />}
      <Facts deployment={deployment.data} />
      <Tabs
        value={tab}
        onValueChange={(value) =>
          router.replace(`/deployments/${id}?tab=${value}`, { scroll: false })
        }
      >
        <TabsList variant="line" className="mb-6 w-full justify-start overflow-x-auto border-b">
          {tabs.map(({ value, label }) => (
            <TabsTrigger key={value} value={value}>
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        {tabs.map(({ value, content }) => (
          <TabsContent key={value} value={value}>
            {content}
          </TabsContent>
        ))}
      </Tabs>
    </>
  );
}

export default function DeploymentPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <DeploymentDetail />
    </Suspense>
  );
}
