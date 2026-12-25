"use client";

import { Plus, Rocket } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { DeployForm } from "@/components/deployments/deploy-form";
import { DeploymentStatus } from "@/components/deployments/deployment-status";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { targetOf, useDeployments, type Deployment } from "@/lib/deployments";
import { formatRelative } from "@/lib/format";
import { useSession } from "@/lib/session";

function DeploymentRow({ deployment }: { deployment: Deployment }) {
  const { live } = deployment;
  return (
    <li className="relative flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 hover:bg-accent/40">
      <div className="min-w-0 flex-1 basis-64">
        <Link
          href={`/deployments/${deployment.id}`}
          className="font-medium outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring focus-visible:after:ring-inset"
        >
          {deployment.name}
        </Link>
        <span className="ml-2 font-mono text-xs text-muted-foreground">{deployment.slug}</span>
        <p className="text-sm text-muted-foreground">
          {targetOf(deployment).kind === "agent" ? "Agent" : "Workflow"}: {deployment.target_name}{" "}
          <span className="font-mono text-xs">v{live.version}</span>
          {" · "}
          {live.rollback_of === null ? "Deployed" : "Rolled back"} {formatRelative(live.created_at)}
        </p>
      </div>
      <DeploymentStatus status={deployment.status} />
    </li>
  );
}

export default function DeploymentsPage() {
  const { can } = useSession();
  const [offset, setOffset] = useState(0);
  const [deploying, setDeploying] = useState(false);
  const deployments = useDeployments(`limit=${PAGE_SIZE}&offset=${offset}`);
  const deploy = can("deployments:write") && (
    <Button onClick={() => setDeploying(true)}>
      <Plus aria-hidden /> Create deployment
    </Button>
  );
  return (
    <>
      <PageHeader
        title="Deployments"
        description="Agents and workflows that other programs can call over HTTP."
        actions={deployments.data?.items.length ? deploy : null}
      />
      {deployments.error ? (
        <ErrorState error={deployments.error} onRetry={() => void deployments.refetch()} />
      ) : !deployments.data ? (
        <ListSkeleton />
      ) : deployments.data.items.length === 0 ? (
        <EmptyState icon={Rocket} title="No deployments yet" action={deploy}>
          {can("deployments:write")
            ? "Deploy a version of an agent or workflow to give it a stable address. It stays on that version until you change it."
            : "Ask a developer to deploy an agent or a workflow."}
        </EmptyState>
      ) : (
        <>
          <ul className="divide-y rounded-lg border">
            {deployments.data.items.map((deployment) => (
              <DeploymentRow key={deployment.id} deployment={deployment} />
            ))}
          </ul>
          <Pagination offset={offset} total={deployments.data.total} onChange={setOffset} />
        </>
      )}
      {deploying && <DeployForm onClose={() => setDeploying(false)} />}
    </>
  );
}
