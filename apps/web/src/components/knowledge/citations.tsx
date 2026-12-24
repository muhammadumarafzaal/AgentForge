import Link from "next/link";

import { place, type Citation } from "@/lib/knowledge";

/** The passages a run found, numbered as the agent refers to them. */
export function Citations({ citations }: { citations: Citation[] }) {
  return (
    <ol className="space-y-1.5 text-sm">
      {citations.map((citation) => (
        <li key={citation.number} className="flex gap-2">
          <span className="font-mono text-muted-foreground tabular-nums">[{citation.number}]</span>
          {citation.document_id ? (
            <span className="min-w-0 break-words">
              <Link
                href={`/knowledge/${citation.knowledge_base_id}/documents/${citation.document_id}`}
                className="underline-offset-4 hover:underline"
              >
                {citation.document_name}
              </Link>
              {place(citation) && (
                <span className="ml-2 text-muted-foreground">{place(citation)}</span>
              )}
            </span>
          ) : (
            <span className="text-muted-foreground">
              This document was deleted, or you do not have access to it.
            </span>
          )}
        </li>
      ))}
    </ol>
  );
}
