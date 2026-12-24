"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Archive, ArchiveRestore } from "lucide-react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { toast } from "sonner";

import { Configure } from "@/components/agents/configure";
import { TestConsole } from "@/components/agents/test-console";
import { Versions } from "@/components/agents/versions";
import { RunTable } from "@/components/runs/run-table";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, errorMessage, type AgentVersion, type Page, type RunSummary } from "@/lib/api";
import { useAgent, useProviders } from "@/lib/queries";
import { useSession } from "@/lib/session";

function AgentRuns({ agentId }: { agentId: string }) {
  const runs = useQuery({
    queryKey: ["runs", "agent", agentId],
    queryFn: () => api.get<Page<RunSummary>>(`/agent-runs?agent_id=${agentId}`),
  });
  if (runs.error) return <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />;
  if (!runs.data) return <ListSkeleton />;
  if (runs.data.items.length === 0)
    return (
      <EmptyState icon={Activity} title="No runs yet">
        Runs from the test console appear here.
      </EmptyState>
    );
  return <RunTable runs={runs.data.items} showAgent={false} />;
}

function AgentDetail() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const tab = useSearchParams().get("tab") ?? "configure";
  const { can } = useSession();
  const queryClient = useQueryClient();
  const agent = useAgent(id);
  const providers = useProviders();
  const versionId = agent.data?.latest_version_id;
  const version = useQuery({
    queryKey: ["agent-version", versionId],
    queryFn: () => api.get<AgentVersion>(`/agent-versions/${versionId}`),
    enabled: Boolean(versionId),
    staleTime: Infinity, // Versions never change.
  });
  const archive = useMutation({
    mutationFn: (archived: boolean) => api.patch(`/agents/${id}`, { archived }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["agents"] }),
    onError: (error) => toast.error(errorMessage(error)),
  });

  const error = agent.error ?? version.error;
  if (error) return <ErrorState error={error} onRetry={() => void agent.refetch()} />;
  if (!agent.data || !version.data) return <ListSkeleton />;

  const archived = agent.data.archived_at !== null;
  const primary = version.data.config.model.primary.provider_id;
  const usesMock = providers.data?.find((p) => p.id === primary)?.kind === "mock";
  return (
    <>
      <PageHeader
        title={agent.data.name}
        description={agent.data.description}
        actions={
          can("agents:write") && (
            <Button
              variant="outline"
              disabled={archive.isPending}
              onClick={() => archive.mutate(!archived)}
            >
              {archived ? <ArchiveRestore aria-hidden /> : <Archive aria-hidden />}
              {archived ? "Restore" : "Archive"}
            </Button>
          )
        }
      />
      {archived && (
        <p className="mb-6 rounded-md border px-4 py-3 text-sm text-muted-foreground">
          This agent is archived. Restore it to edit or run it.
        </p>
      )}
      <Tabs
        value={tab}
        onValueChange={(value) => router.replace(`/agents/${id}?tab=${value}`, { scroll: false })}
      >
        <TabsList variant="line" className="mb-6 w-full justify-start border-b">
          <TabsTrigger value="configure">Configure</TabsTrigger>
          <TabsTrigger value="test">Test</TabsTrigger>
          <TabsTrigger value="versions">Versions</TabsTrigger>
          <TabsTrigger value="runs">Runs</TabsTrigger>
        </TabsList>
        {/* Kept mounted so unsaved edits survive a look at another tab. */}
        <TabsContent value="configure" keepMounted>
          <Configure agent={agent.data} version={version.data} />
        </TabsContent>
        <TabsContent value="test" keepMounted>
          {archived ? null : <TestConsole agent={agent.data} usesMock={usesMock} />}
        </TabsContent>
        <TabsContent value="versions">
          <Versions agentId={id} />
        </TabsContent>
        <TabsContent value="runs">
          <AgentRuns agentId={id} />
        </TabsContent>
      </Tabs>
    </>
  );
}

export default function AgentPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <AgentDetail />
    </Suspense>
  );
}
