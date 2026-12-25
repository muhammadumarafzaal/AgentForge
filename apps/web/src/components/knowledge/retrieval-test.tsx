"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { Search } from "lucide-react";
import Link from "next/link";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { RetrievalFields } from "@/components/knowledge/retrieval-fields";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { api, errorMessage } from "@/lib/api";
import {
  defaultRetrieval,
  matchReason,
  place,
  retrievalFields,
  toRetrieval,
  type KnowledgeBase,
  type Passage,
} from "@/lib/knowledge";

const schema = z.object({
  ...retrievalFields,
  query: z.string().trim().min(1, "Enter a question.").max(2000),
});
type Values = z.infer<typeof schema>;

export function RetrievalTest({ base }: { base: KnowledgeBase }) {
  const form = useForm<Values, unknown, Values>({
    resolver: zodResolver(schema),
    defaultValues: { ...defaultRetrieval, query: "" },
  });
  const search = useMutation({
    mutationFn: ({ query, ...settings }: Values) =>
      api.post<Passage[]>(`/knowledge-bases/${base.id}/search`, {
        query,
        settings: toRetrieval(settings),
      }),
  });
  return (
    <div className="grid gap-6 lg:grid-cols-[24rem_1fr]">
      <form noValidate onSubmit={form.handleSubmit((values) => search.mutate(values))}>
        <FieldGroup>
          <TextField form={form} name="query" label="Question" multiline />
          <RetrievalFields form={form} />
          <Button type="submit" className="w-fit" disabled={search.isPending}>
            <Search aria-hidden /> {search.isPending ? "Searching…" : "Search"}
          </Button>
          <p className="text-sm text-muted-foreground">
            Finds what an agent would find for you. Documents you may not read are left out.
            {base.embedding_provider_kind === "mock" &&
              " This knowledge base uses mock embeddings, which match shared words only."}
          </p>
        </FieldGroup>
      </form>
      <section aria-label="Results" aria-live="polite" aria-busy={search.isPending}>
        {search.error ? (
          <p role="alert" className="text-sm text-destructive">
            {errorMessage(search.error)}
          </p>
        ) : !search.data ? (
          <p className="rounded-lg border px-6 py-12 text-center text-sm text-muted-foreground">
            The passages found appear here, best first.
          </p>
        ) : search.data.length === 0 ? (
          <p className="rounded-lg border px-6 py-12 text-center text-sm text-muted-foreground">
            No passage was found. Lower the minimum similarity, remove attributes, or check that the
            documents are ready.
          </p>
        ) : (
          <ol className="space-y-3">
            {search.data.map((passage) => (
              <li key={passage.chunk_id} className="rounded-lg border bg-card text-sm">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b px-4 py-2.5">
                  <span className="font-mono text-muted-foreground">[{passage.number}]</span>
                  <Link
                    href={`/knowledge/${base.id}/documents/${passage.document_id}`}
                    className="min-w-0 font-medium break-words underline-offset-4 hover:underline"
                  >
                    {passage.document_name}
                  </Link>
                  <span className="text-muted-foreground">{place(passage)}</span>
                  <span className="ml-auto whitespace-nowrap tabular-nums">
                    Score {passage.score.toFixed(2)}
                  </span>
                </div>
                <p className="max-h-60 overflow-auto px-4 py-3 leading-relaxed break-words whitespace-pre-wrap">
                  {passage.content}
                </p>
                <p className="border-t px-4 py-2 text-xs text-muted-foreground">
                  {matchReason(passage)}
                </p>
              </li>
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}
