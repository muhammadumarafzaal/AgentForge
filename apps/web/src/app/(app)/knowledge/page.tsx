"use client";

import { BookOpen, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { CreateKnowledgeBase } from "@/components/knowledge/create-knowledge-base";
import { MemoryList } from "@/components/knowledge/memory-list";
import { Picker } from "@/components/picker";
import { MockBadge } from "@/components/run-status";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatNumber } from "@/lib/format";
import { useKnowledgeBases } from "@/lib/knowledge";
import { useProjects } from "@/lib/queries";
import { useSession } from "@/lib/session";

function KnowledgeBases() {
  const { can } = useSession();
  const [project, setProject] = useState<string>();
  const [creating, setCreating] = useState(false);
  const projects = useProjects();
  const bases = useKnowledgeBases(project);
  const names = new Map(projects.data?.items.map((p) => [p.id, p.name]));
  const createButton = can("knowledge:write") && (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden /> Create knowledge base
    </Button>
  );
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <Picker
          aria-label="Project"
          className="w-48"
          value={project ?? "all"}
          onChange={(value) => setProject(value === "all" ? undefined : value)}
          options={[
            { value: "all", label: "All projects" },
            ...(projects.data?.items ?? []).map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
        {createButton}
      </div>
      {bases.error ? (
        <ErrorState error={bases.error} onRetry={() => void bases.refetch()} />
      ) : !bases.data ? (
        <ListSkeleton />
      ) : bases.data.items.length === 0 ? (
        <EmptyState
          icon={BookOpen}
          title={project ? "No knowledge bases in this project" : "No knowledge bases yet"}
        >
          A knowledge base holds documents that agents can search and quote.
        </EmptyState>
      ) : (
        <ul className="divide-y rounded-lg border">
          {bases.data.items.map((base) => (
            <li key={base.id}>
              <Link
                href={`/knowledge/${base.id}`}
                className="flex items-center gap-4 px-4 py-3 outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
              >
                <span className="min-w-0 flex-1">
                  <span className="mr-2 font-medium">{base.name}</span>
                  {base.embedding_provider_kind === "mock" && <MockBadge />}
                  {base.description && (
                    <span className="block truncate text-sm text-muted-foreground">
                      {base.description}
                    </span>
                  )}
                </span>
                <span className="hidden text-sm text-muted-foreground sm:block">
                  {names.get(base.project_id)}
                </span>
                <span className="text-right text-sm whitespace-nowrap text-muted-foreground tabular-nums">
                  {formatNumber(base.documents)} {base.documents === 1 ? "document" : "documents"}
                  {base.failed > 0 && (
                    <span className="block text-destructive">{base.failed} failed</span>
                  )}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {creating && <CreateKnowledgeBase projectId={project} onClose={() => setCreating(false)} />}
    </>
  );
}

function KnowledgeHub() {
  const router = useRouter();
  const tab = useSearchParams().get("tab") ?? "bases";
  return (
    <>
      <PageHeader title="Knowledge Hub" />
      <Tabs
        value={tab}
        onValueChange={(value) => router.replace(`/knowledge?tab=${value}`, { scroll: false })}
      >
        <TabsList variant="line" className="mb-6 w-full justify-start border-b">
          <TabsTrigger value="bases">Knowledge bases</TabsTrigger>
          <TabsTrigger value="memory">Memory</TabsTrigger>
        </TabsList>
        <TabsContent value="bases">
          <KnowledgeBases />
        </TabsContent>
        <TabsContent value="memory">
          <MemoryList />
        </TabsContent>
      </Tabs>
    </>
  );
}

export default function KnowledgePage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <KnowledgeHub />
    </Suspense>
  );
}
