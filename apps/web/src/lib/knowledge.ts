import { useQuery } from "@tanstack/react-query";
import { z } from "zod";

import { api, request, type Member, type Page } from "./api";
import type { components } from "./api-types";
import { PROXY_LIMIT_MB } from "./limits";

type Schemas = components["schemas"];
export type KnowledgeBase = Schemas["KnowledgeBaseOut"];
export type KnowledgeDocument = Schemas["DocumentOut"];
export type DocumentStatus = Schemas["DocumentStatus"];
export type DocumentChunk = Schemas["ChunkOut"];
export type EmbeddingModel = Schemas["EmbeddingModelOut"];
export type Passage = Schemas["PassageOut"];
export type Citation = Schemas["CitationOut"];
export type Memory = Schemas["MemoryOut"];
export type MemoryNamespace = Schemas["MemoryNamespace"];
export type Thread = Schemas["ThreadOut"];
export type ThreadDetail = Schemas["ThreadDetailOut"];
export type RetrievalSettings = Schemas["RetrievalSettings"];

export const useKnowledgeBases = (projectId?: string) =>
  useQuery({
    queryKey: ["knowledge-bases", "list", projectId ?? "all"],
    queryFn: () =>
      api.get<Page<KnowledgeBase>>(
        `/knowledge-bases?limit=100${projectId ? `&project_id=${projectId}` : ""}`,
      ),
  });

export const useKnowledgeBase = (id: string) =>
  useQuery({
    queryKey: ["knowledge-bases", id],
    queryFn: () => api.get<KnowledgeBase>(`/knowledge-bases/${id}`),
  });

export const useEmbeddingModels = () =>
  useQuery({
    queryKey: ["embedding-models"],
    queryFn: () => api.get<EmbeddingModel[]>("/embedding-models"),
    staleTime: Infinity,
  });

export const useMembers = () =>
  useQuery({
    queryKey: ["members"],
    queryFn: () => api.get<Member[]>("/organizations/current/members"),
  });

/** Send a file as the raw request body. The server answers 200 when it already has the content. */
export async function uploadDocument(
  knowledgeBaseId: string,
  file: File,
  allowedUserId?: string,
): Promise<{ document: KnowledgeDocument; unchanged: boolean }> {
  if (file.size > PROXY_LIMIT_MB * 1_000_000) throw new Error("This file is too large to upload.");
  const query = new URLSearchParams({ name: file.name });
  if (allowedUserId) query.set("allowed_user_id", allowedUserId);
  const response = await request(`/knowledge-bases/${knowledgeBaseId}/documents?${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  return { document: await response.json(), unchanged: response.status === 200 };
}

export const isIndexing = (document: { status: DocumentStatus }) =>
  document.status === "pending" || document.status === "processing";

export const ACCEPTED_FILES = ".pdf,.docx,.md,.markdown,.txt,.csv";

const integer = (min: number, max: number) =>
  z
    .number(`Enter a number from ${min} to ${max}.`)
    .int("Enter a whole number.")
    .min(min, `Enter at least ${min}.`)
    .max(max, `Enter at most ${max}.`);

export const indexSchema = z
  .object({
    provider_id: z.string().min(1, "Choose a provider."),
    model: z.string().trim().min(1, "Enter a model.").max(200),
    dimensions: integer(8, 4096),
    chunk_size: integer(50, 2000),
    chunk_overlap: integer(0, 1000),
  })
  .refine((value) => value.chunk_overlap * 2 <= value.chunk_size, {
    path: ["chunk_overlap"],
    message: "Enter at most half of the passage size.",
  });
export type IndexForm = z.infer<typeof indexSchema>;

export const toIndexSettings = (form: IndexForm) => ({
  embedding: { provider_id: form.provider_id, model: form.model, dimensions: form.dimensions },
  chunking: { size: form.chunk_size, overlap: form.chunk_overlap },
});

/** Attributes are edited as text, one "name = value" per line. */
export const formatAttributes = (attributes: Record<string, string>) =>
  Object.entries(attributes)
    .map(([name, value]) => `${name} = ${value}`)
    .join("\n");

export const attributeLines = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

export const parseAttributes = (text: string): Record<string, string> =>
  Object.fromEntries(
    attributeLines(text).map((line) => {
      const split = line.indexOf("=");
      return [line.slice(0, split).trim(), line.slice(split + 1).trim()];
    }),
  );

export const attributesSchema = z
  .string()
  .refine((text) => attributeLines(text).every((line) => line.indexOf("=") > 0), {
    message: "Write each line as name = value.",
  });

export const RETRIEVAL_MODES = [
  { value: "hybrid", label: "Meaning and words" },
  { value: "vector", label: "Meaning only" },
  { value: "keyword", label: "Words only" },
];

/** The retrieval settings, as form fields shared by agents and the retrieval test. */
export const retrievalFields = {
  retrieval_mode: z.enum(["hybrid", "vector", "keyword"]),
  top_k: integer(1, 20),
  min_similarity: z
    .number("Enter a number from -1 to 1.")
    .min(-1, "Enter at least -1.")
    .max(1, "Enter at most 1.")
    .nullable(),
  filter: attributesSchema,
};
export type RetrievalForm = z.infer<z.ZodObject<typeof retrievalFields>>;

export const defaultRetrieval: RetrievalForm = {
  retrieval_mode: "hybrid",
  top_k: 5,
  min_similarity: null,
  filter: "",
};

export const toRetrieval = (form: RetrievalForm) => ({
  mode: form.retrieval_mode,
  top_k: form.top_k,
  min_similarity: form.retrieval_mode === "keyword" ? null : form.min_similarity,
  attributes: parseAttributes(form.filter),
});

export const fromRetrieval = (settings: RetrievalSettings): RetrievalForm => ({
  retrieval_mode: settings.mode,
  top_k: settings.top_k,
  min_similarity: settings.min_similarity ?? null,
  filter: formatAttributes(settings.attributes),
});

/** Say in words why a passage was found. */
export function matchReason(
  passage: Pick<Passage, "similarity" | "vector_rank" | "keyword_rank" | "matched_terms">,
): string {
  const reasons = [];
  if (passage.vector_rank !== null)
    reasons.push(
      `number ${passage.vector_rank} by meaning` +
        (passage.similarity === null ? "" : ` (similarity ${passage.similarity.toFixed(2)})`),
    );
  if (passage.keyword_rank !== null)
    reasons.push(
      `number ${passage.keyword_rank} by words` +
        (passage.matched_terms.length ? ` (${passage.matched_terms.join(", ")})` : ""),
    );
  const text = reasons.join(" and ");
  return text ? `Ranked ${text}` : "";
}

/** Where a passage stands in its document, for example "Page 3, Refunds". */
export const place = (passage: { page?: number | null; section?: string | null }) =>
  [passage.page ? `Page ${passage.page}` : null, passage.section].filter(Boolean).join(", ");

export function formatBytes(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} KB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}
