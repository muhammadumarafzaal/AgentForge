"use client";

import Link from "next/link";
import { useState } from "react";

import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { DailyUsageChart } from "@/components/usage/daily-usage-chart";
import { Limits } from "@/components/usage/limits";
import { LimitsForm } from "@/components/usage/limits-form";
import { formatCost, formatNumber } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useUsage, type Usage } from "@/lib/usage";

function UnknownCost({ calls }: { calls: number }) {
  return (
    <p role="note" className="rounded-lg border border-warning/40 p-4 text-sm">
      {calls === 1
        ? "1 model call this month has no known price."
        : `${formatNumber(calls)} model calls this month have no known price.`}{" "}
      The real cost is higher than shown, and a cost limit cannot count these calls. You can enter
      prices under{" "}
      <Link href="/integrations" className="underline">
        Integrations
      </Link>
      .
    </p>
  );
}

function AgentUsage({ agents }: { agents: Usage["agents"] }) {
  if (agents.length === 0)
    return <p className="text-sm text-muted-foreground">No agent has run this month.</p>;
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Agent</TableHead>
            <TableHead className="text-right">Runs</TableHead>
            <TableHead className="text-right">With the mock model</TableHead>
            <TableHead className="text-right">Tokens</TableHead>
            <TableHead className="text-right">Known cost</TableHead>
            <TableHead className="text-right">Runs with unknown cost</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {agents.map((agent) => (
            <TableRow key={agent.agent_id}>
              <TableCell>
                <Link href={`/agents/${agent.agent_id}`} className="font-medium hover:underline">
                  {agent.agent_name}
                </Link>
              </TableCell>
              <TableCell className="text-right tabular-nums">{formatNumber(agent.runs)}</TableCell>
              <TableCell className="text-right tabular-nums">
                {formatNumber(agent.mock_runs)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatNumber(agent.tokens)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatCost(agent.cost_usd)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatNumber(agent.unpriced_runs)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

export default function UsagePage() {
  const { can } = useSession();
  const usage = useUsage();
  const [editing, setEditing] = useState(false);
  if (usage.error) return <ErrorState error={usage.error} onRetry={() => void usage.refetch()} />;
  if (!usage.data) return <ListSkeleton />;
  const { plan, limits, unpriced_calls, daily, agents } = usage.data;
  return (
    <>
      <PageHeader
        title="Usage and Billing"
        description={`${plan.name} plan. Billing is not connected: nothing is charged.`}
        actions={
          can("org:manage") && (
            <Button variant="outline" onClick={() => setEditing(true)}>
              Set limits
            </Button>
          )
        }
      />
      <div className="space-y-8">
        {unpriced_calls > 0 && <UnknownCost calls={unpriced_calls} />}
        <section>
          <h2 className="mb-2 font-medium">Limits</h2>
          <Limits limits={limits} />
        </section>
        <section>
          <h2 className="mb-2 font-medium">History</h2>
          <DailyUsageChart daily={daily} />
        </section>
        <section>
          <h2 className="mb-2 font-medium">Agents with the most runs this month</h2>
          <AgentUsage agents={agents} />
        </section>
      </div>
      {editing && <LimitsForm limits={limits} onClose={() => setEditing(false)} />}
    </>
  );
}
