"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmButton } from "@/components/confirm-button";
import { FormDialog } from "@/components/form-dialog";
import { DocumentAccess, describeAccess } from "@/components/knowledge/document-access";
import { DocumentStatusLabel } from "@/components/knowledge/document-status";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { api, errorMessage, type Page } from "@/lib/api";
import { formatNumber, formatShortDate } from "@/lib/format";
import {
  attributesSchema,
  formatAttributes,
  formatBytes,
  isIndexing,
  parseAttributes,
  place,
  useKnowledgeBase,
  useMembers,
  type DocumentChunk,
  type KnowledgeDocument,
} from "@/lib/knowledge";
import { useSession } from "@/lib/session";

function Passages({ document }: { document: KnowledgeDocument }) {
  const [offset, setOffset] = useState(0);
  const chunks = useQuery({
    // A new version or a new index has new passages.
    queryKey: ["documents", document.id, "chunks", document.indexed_at, offset],
    queryFn: () =>
      api.get<Page<DocumentChunk>>(
        `/documents/${document.id}/chunks?limit=${PAGE_SIZE}&offset=${offset}`,
      ),
    placeholderData: (previous) => previous,
  });
  if (chunks.error)
    return <ErrorState error={chunks.error} onRetry={() => void chunks.refetch()} />;
  if (!chunks.data) return <ListSkeleton />;
  return (
    <>
      <ol className="divide-y rounded-lg border">
        {chunks.data.items.map((chunk) => (
          <li key={chunk.id} className="px-4 py-3">
            <p className="mb-1.5 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
              <span className="tabular-nums">Passage {chunk.position + 1}</span>
              {place(chunk) && <span>{place(chunk)}</span>}
              <span>About {formatNumber(chunk.token_count)} tokens</span>
            </p>
            <p className="text-sm leading-relaxed break-words whitespace-pre-wrap">
              {chunk.content}
            </p>
          </li>
        ))}
      </ol>
      <Pagination offset={offset} total={chunks.data.total} onChange={setOffset} />
    </>
  );
}

const schema = z.object({ attributes: attributesSchema });

function EditAttributes({
  document,
  onClose,
  onSaved,
}: {
  document: KnowledgeDocument;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const form = useForm({
    resolver: zodResolver(schema),
    defaultValues: { attributes: formatAttributes(document.attributes) },
  });
  const save = useMutation({
    mutationFn: ({ attributes }: z.infer<typeof schema>) =>
      api.patch(`/documents/${document.id}`, { attributes: parseAttributes(attributes) }),
    onSuccess: async () => {
      await onSaved();
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Edit attributes"
      description="Searches can be limited to documents with certain attributes."
      submitLabel="Save"
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <TextField
        form={form}
        name="attributes"
        label="Attributes"
        multiline
        className="min-h-28 font-mono text-[13px]"
        placeholder={"department = finance\nyear = 2026"}
        description="One per line, written as name = value."
      />
    </FormDialog>
  );
}

export default function DocumentPage() {
  const { id, documentId } = useParams<{ id: string; documentId: string }>();
  const { can } = useSession();
  const canWrite = can("knowledge:write");
  const router = useRouter();
  const queryClient = useQueryClient();
  const members = useMembers();
  const base = useKnowledgeBase(id);
  const [editing, setEditing] = useState<"access" | "attributes" | null>(null);
  const query = useQuery({
    queryKey: ["documents", documentId],
    queryFn: () => api.get<KnowledgeDocument>(`/documents/${documentId}`),
    refetchInterval: ({ state }) => (state.data && isIndexing(state.data) ? 1500 : false),
  });
  const refresh = async () => {
    void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
    await queryClient.invalidateQueries({ queryKey: ["documents", documentId] });
  };
  const reindex = useMutation({
    mutationFn: () => api.post(`/documents/${documentId}/reindex`),
    onSuccess: refresh,
    onError: (error) => toast.error(errorMessage(error)),
  });
  const remove = useMutation({
    mutationFn: () => api.delete(`/documents/${documentId}`),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ["documents", documentId] });
      void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
      router.push(`/knowledge/${id}`);
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  if (query.error) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  if (!query.data) return <ListSkeleton />;
  const document = query.data;
  const attributes = Object.entries(document.attributes);
  const facts: [string, ReactNode][] = [
    ["Status", <DocumentStatusLabel key="status" status={document.status} />],
    ["Version", document.version],
    ["Size", formatBytes(document.size_bytes)],
    ["Pages", document.page_count ?? "–"],
    ["Passages", document.status === "ready" ? formatNumber(document.chunk_count) : "–"],
    ["Updated", formatShortDate(document.updated_at)],
  ];
  return (
    <>
      <Link
        href={`/knowledge/${id}`}
        className="mb-2 inline-block text-sm text-muted-foreground underline-offset-4 hover:underline"
      >
        {base.data?.name ?? "Knowledge base"}
      </Link>
      <PageHeader
        title={document.name}
        actions={
          canWrite && (
            <>
              <Button
                variant="outline"
                size="sm"
                disabled={reindex.isPending || isIndexing(document)}
                onClick={() => reindex.mutate()}
              >
                {document.status === "failed" ? "Try again" : "Process again"}
              </Button>
              <ConfirmButton
                label="Delete"
                title={`Delete ${document.name}?`}
                description="The file and its passages are removed. This cannot be undone."
                onConfirm={() => remove.mutate()}
              />
            </>
          )
        }
      />
      <div className="space-y-8">
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-3 lg:grid-cols-6">
          {facts.map(([label, value]) => (
            <div key={label} className="bg-card px-4 py-3">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="mt-1 text-sm">{value}</dd>
            </div>
          ))}
        </dl>
        {document.status === "failed" && (
          <div role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm">
            <p className="text-destructive">{document.error_message}</p>
            <p className="mt-1 font-mono text-xs text-muted-foreground">{document.error_code}</p>
          </div>
        )}
        <dl className="divide-y rounded-lg border text-sm">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
            <dt className="w-24 font-medium">Access</dt>
            <dd className="min-w-0 flex-1 basis-48">
              {describeAccess(document, members.data ?? [])}
            </dd>
            {canWrite && (
              <dd>
                <Button variant="outline" size="sm" onClick={() => setEditing("access")}>
                  Change access
                </Button>
              </dd>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
            <dt className="w-24 font-medium">Attributes</dt>
            <dd className="min-w-0 flex-1 basis-48 break-words">
              {attributes.length === 0 ? (
                <span className="text-muted-foreground">None</span>
              ) : (
                attributes.map(([name, value]) => `${name} = ${value}`).join(", ")
              )}
            </dd>
            {canWrite && (
              <dd>
                <Button variant="outline" size="sm" onClick={() => setEditing("attributes")}>
                  Edit attributes
                </Button>
              </dd>
            )}
          </div>
        </dl>
        <section>
          <h2 className="mb-2 font-medium">Passages</h2>
          {document.status === "ready" ? (
            <Passages document={document} />
          ) : (
            <p className="text-sm text-muted-foreground">
              {document.status === "failed"
                ? "The document could not be processed, so it has no passages."
                : "The passages appear here when the document is ready."}
            </p>
          )}
        </section>
      </div>
      {editing === "access" && (
        <DocumentAccess document={document} onClose={() => setEditing(null)} onSaved={refresh} />
      )}
      {editing === "attributes" && (
        <EditAttributes document={document} onClose={() => setEditing(null)} onSaved={refresh} />
      )}
    </>
  );
}
