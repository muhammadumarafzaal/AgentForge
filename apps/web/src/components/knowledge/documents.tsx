"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleX, FileText, LoaderCircle, Lock, Upload, X } from "lucide-react";
import Link from "next/link";
import { useDeferredValue, useRef, useState } from "react";
import { toast } from "sonner";

import { DocumentStatusLabel } from "@/components/knowledge/document-status";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, errorMessage, type Page } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import {
  ACCEPTED_FILES,
  formatBytes,
  isIndexing,
  uploadDocument,
  type KnowledgeBase,
  type KnowledgeDocument,
} from "@/lib/knowledge";
import { useSession } from "@/lib/session";
import { cn } from "cn";

type UploadItem = {
  id: number;
  file: File;
  /** The person allowed to read it, or undefined for everyone in the project. */
  onlyFor?: string;
  state: "waiting" | "uploading" | "done" | "failed";
  message?: string;
};

const ICONS = {
  waiting: { icon: LoaderCircle, tone: "text-muted-foreground" },
  uploading: { icon: LoaderCircle, tone: "text-running animate-spin" },
  done: { icon: CircleCheck, tone: "text-success" },
  failed: { icon: CircleX, tone: "text-destructive" },
};
const TEXT = { waiting: "Waiting", uploading: "Uploading", done: "Uploaded", failed: "Failed" };

function UploadArea({ base }: { base: KnowledgeBase }) {
  const { user } = useSession();
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const nextId = useRef(0);
  const [readers, setReaders] = useState("project");
  const [dragging, setDragging] = useState(false);
  const [uploads, setUploads] = useState<UploadItem[]>([]);

  const change = (id: number, changes: Partial<UploadItem>) =>
    setUploads((items) => items.map((item) => (item.id === id ? { ...item, ...changes } : item)));

  async function send({ id, file, onlyFor }: UploadItem) {
    change(id, { state: "uploading", message: undefined });
    try {
      const { document, unchanged } = await uploadDocument(base.id, file, onlyFor);
      change(id, {
        state: "done",
        message: unchanged
          ? `Already here as ${document.name}. Nothing was changed.`
          : document.version > 1
            ? `Replaced the earlier file. This is version ${document.version}.`
            : undefined,
      });
      await queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
    } catch (error) {
      change(id, { state: "failed", message: errorMessage(error) });
    }
  }
  // One file at a time, so many files do not run into the server's limits together.
  const enqueue = (item: UploadItem) => {
    queue.current = queue.current.then(() => send(item));
  };
  function add(files: FileList | null) {
    const items = Array.from(files ?? [], (file) => ({
      id: nextId.current++,
      file,
      onlyFor: readers === "me" ? user.id : undefined,
      state: "waiting" as const,
    }));
    setUploads((current) => [...current, ...items]);
    items.forEach(enqueue);
  }
  const busy = uploads.some((item) => item.state === "waiting" || item.state === "uploading");

  return (
    <section aria-label="Upload" className="mb-6 space-y-3">
      <div
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          add(event.dataTransfer.files);
        }}
        className={cn(
          "flex flex-wrap items-center gap-4 rounded-lg border border-dashed p-4",
          dragging && "border-primary bg-accent/40",
        )}
      >
        <div className="min-w-0 flex-1 basis-56">
          <Button type="button" onClick={() => input.current?.click()}>
            <Upload aria-hidden /> Upload files
          </Button>
          <input
            ref={input}
            type="file"
            multiple
            hidden
            aria-label="Files"
            accept={ACCEPTED_FILES}
            onChange={(event) => {
              add(event.target.files);
              // Lets the same file be chosen again.
              event.target.value = "";
            }}
          />
          <p className="mt-2 text-sm text-muted-foreground">
            Or drop them here. PDF, Word, Markdown, text or CSV.
          </p>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="readers">Who can read new files</Label>
          <Picker
            id="readers"
            className="w-64"
            value={readers}
            onChange={setReaders}
            options={[
              { value: "project", label: "Everyone in the project" },
              { value: "me", label: "Only me and owners" },
            ]}
          />
        </div>
      </div>
      {uploads.length > 0 && (
        <div className="rounded-lg border">
          <ul className="divide-y" aria-live="polite">
            {uploads.map((item) => {
              const { icon: Icon, tone } = ICONS[item.state];
              return (
                <li key={item.id} className="flex items-start gap-3 px-4 py-2.5 text-sm">
                  <Icon className={cn("mt-0.5 size-4 shrink-0", tone)} aria-hidden />
                  <div className="min-w-0 flex-1">
                    <p className="break-words">
                      {item.file.name}{" "}
                      <span className="text-muted-foreground">{TEXT[item.state]}</span>
                    </p>
                    {item.message && (
                      <p
                        className={
                          item.state === "failed" ? "text-destructive" : "text-muted-foreground"
                        }
                      >
                        {item.message}
                      </p>
                    )}
                  </div>
                  {item.state === "failed" && (
                    <Button
                      variant="outline"
                      size="sm"
                      aria-label={`Upload ${item.file.name} again`}
                      onClick={() => {
                        change(item.id, { state: "waiting", message: undefined });
                        enqueue(item);
                      }}
                    >
                      Try again
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
          {!busy && (
            <div className="border-t px-2 py-1.5">
              <Button variant="ghost" size="sm" onClick={() => setUploads([])}>
                <X aria-hidden /> Clear list
              </Button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}

export function Documents({ base }: { base: KnowledgeBase }) {
  const { can } = useSession();
  const canWrite = can("knowledge:write");
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [offset, setOffset] = useState(0);
  const q = useDeferredValue(search);
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (q) params.set("q", q);
  if (status !== "all") params.set("status", status);
  const documents = useQuery({
    queryKey: ["knowledge-bases", base.id, "documents", params.toString()],
    queryFn: () =>
      api.get<Page<KnowledgeDocument>>(`/knowledge-bases/${base.id}/documents?${params}`),
    placeholderData: (previous) => previous,
    refetchInterval: ({ state }) => (state.data?.items.some(isIndexing) ? 1500 : false),
  });
  const retry = useMutation({
    mutationFn: (id: string) => api.post(`/documents/${id}/reindex`),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] }),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const filtered = Boolean(q) || status !== "all";

  return (
    <>
      {canWrite && <UploadArea base={base} />}
      <div className="mb-4 flex flex-wrap gap-2">
        <Input
          type="search"
          aria-label="Search documents by name"
          placeholder="Search by name"
          className="w-64"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
        />
        <Picker
          aria-label="Status"
          className="w-40"
          value={status}
          onChange={(value) => {
            setStatus(value);
            setOffset(0);
          }}
          options={[
            { value: "all", label: "Any status" },
            { value: "ready", label: "Ready" },
            { value: "processing", label: "Processing" },
            { value: "pending", label: "Waiting" },
            { value: "failed", label: "Failed" },
          ]}
        />
      </div>
      {documents.error ? (
        <ErrorState error={documents.error} onRetry={() => void documents.refetch()} />
      ) : !documents.data ? (
        <ListSkeleton />
      ) : documents.data.items.length === 0 ? (
        <EmptyState icon={FileText} title={filtered ? "No matching documents" : "No documents yet"}>
          {filtered
            ? "Try another name or status."
            : canWrite
              ? "Upload a file. It can be searched as soon as it is ready."
              : "There are no documents here that you may read."}
        </EmptyState>
      ) : (
        <>
          <ul aria-label="Documents" className="divide-y rounded-lg border">
            {documents.data.items.map((document) => (
              <li
                key={document.id}
                className="relative flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 hover:bg-accent/40"
              >
                <div className="min-w-0 flex-1 basis-56">
                  <Link
                    href={`/knowledge/${base.id}/documents/${document.id}`}
                    className="font-medium break-words outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring"
                  >
                    {document.name}
                  </Link>
                  <p className="flex flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
                    <span className="uppercase">{document.type}</span>
                    <span>{formatBytes(document.size_bytes)}</span>
                    {document.version > 1 && <span>Version {document.version}</span>}
                    {document.status === "ready" && (
                      <span>
                        {formatNumber(document.chunk_count)}{" "}
                        {document.chunk_count === 1 ? "passage" : "passages"}
                      </span>
                    )}
                    {document.visibility === "restricted" && (
                      <span className="inline-flex items-center gap-1">
                        <Lock className="size-3" aria-hidden /> Restricted
                      </span>
                    )}
                  </p>
                  {document.status === "failed" && (
                    <p className="mt-1 text-sm text-destructive">{document.error_message}</p>
                  )}
                </div>
                <DocumentStatusLabel status={document.status} />
                {document.status === "failed" && canWrite && (
                  <Button
                    variant="outline"
                    size="sm"
                    className="relative"
                    aria-label={`Process ${document.name} again`}
                    disabled={retry.isPending}
                    onClick={() => retry.mutate(document.id)}
                  >
                    Try again
                  </Button>
                )}
              </li>
            ))}
          </ul>
          <Pagination offset={offset} total={documents.data.total} onChange={setOffset} />
        </>
      )}
    </>
  );
}
