"use client";

import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { Documents } from "@/components/knowledge/documents";
import { KnowledgeSettings } from "@/components/knowledge/knowledge-settings";
import { RetrievalTest } from "@/components/knowledge/retrieval-test";
import { MockBadge } from "@/components/run-status";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useKnowledgeBase } from "@/lib/knowledge";
import { useSession } from "@/lib/session";

function KnowledgeBaseDetail() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const tab = useSearchParams().get("tab") ?? "documents";
  const { can } = useSession();
  const query = useKnowledgeBase(id);
  if (query.error) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  if (!query.data) return <ListSkeleton />;
  const base = query.data;
  return (
    <>
      <Link
        href="/knowledge"
        className="mb-2 inline-block text-sm text-muted-foreground underline-offset-4 hover:underline"
      >
        Knowledge Hub
      </Link>
      <PageHeader
        title={
          <span className="flex items-center gap-3">
            <span className="truncate">{base.name}</span>
            {base.embedding_provider_kind === "mock" && <MockBadge />}
          </span>
        }
        description={base.description}
      />
      <Tabs
        value={tab}
        onValueChange={(value) => router.replace(`/knowledge/${id}?tab=${value}`, { scroll: false })}
      >
        <TabsList variant="line" className="mb-6 w-full justify-start border-b">
          <TabsTrigger value="documents">Documents</TabsTrigger>
          {can("agents:run") && <TabsTrigger value="test">Test retrieval</TabsTrigger>}
          <TabsTrigger value="settings">Settings</TabsTrigger>
        </TabsList>
        <TabsContent value="documents">
          <Documents base={base} />
        </TabsContent>
        {can("agents:run") && (
          <TabsContent value="test" keepMounted>
            <RetrievalTest base={base} />
          </TabsContent>
        )}
        <TabsContent value="settings">
          <KnowledgeSettings base={base} />
        </TabsContent>
      </Tabs>
    </>
  );
}

export default function KnowledgeBasePage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <KnowledgeBaseDetail />
    </Suspense>
  );
}
