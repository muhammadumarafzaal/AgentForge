"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ListChecks, Plus, Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ExampleDialog } from "@/components/evaluation/example-dialog";
import { ImportDialog } from "@/components/evaluation/import-dialog";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { EmptyState } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { LeaveGuard } from "@/components/workflows/leave-guard";
import { api, errorMessage } from "@/lib/api";
import {
  toExample,
  type DatasetVersion,
  type DatasetVersionDetail,
  type Example,
} from "@/lib/evaluation";

type Draft = Example[];

const expectations = (example: Example) =>
  [
    example.expected_tools &&
      (example.expected_tools.length === 0
        ? "No tool"
        : example.expected_tools.map((tool) => tool.name).join(", ")),
    example.expected_sources?.join(", "),
  ]
    .filter(Boolean)
    .join(" · ");

/** Edits a copy of one version. Saving adds the next version, and leaves this one as it is. */
export function ExamplesEditor({
  version,
  nextNumber,
  readOnly,
  onEdit,
  onSaved,
}: {
  version: DatasetVersionDetail;
  nextNumber: number;
  readOnly: boolean;
  /** Called with the first change, so that a version of someone else does not replace the draft. */
  onEdit: () => void;
  onSaved: () => void;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [note, setNote] = useState("");
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const [importing, setImporting] = useState(false);
  const examples: Example[] = draft ?? version.examples;

  function change(next: Example[]) {
    setDraft(next);
    onEdit();
    if (offset >= next.length) setOffset(Math.max(0, offset - PAGE_SIZE));
  }

  const save = useMutation({
    mutationFn: () =>
      api.post<DatasetVersion>(`/datasets/${version.dataset_id}/versions`, {
        base_version: version.number,
        note,
        examples: examples.map(toExample),
      }),
    onSuccess: async (saved) => {
      await queryClient.invalidateQueries({ queryKey: ["datasets"] });
      toast.success(`Saved version ${saved.number}`);
      onSaved();
    },
  });

  return (
    <>
      <LeaveGuard active={draft !== null && !save.isSuccess} />
      {!readOnly && (
        <div className="mb-4 flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => setEditing("new")}>
            <Plus aria-hidden /> Add example
          </Button>
          <Button variant="outline" onClick={() => setImporting(true)}>
            <Upload aria-hidden /> Import
          </Button>
        </div>
      )}
      {examples.length === 0 ? (
        <EmptyState icon={ListChecks} title="No examples in this version">
          {!readOnly &&
            "Add examples here, import a file, or open a finished run and add it from there."}
        </EmptyState>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-10 text-right">#</TableHead>
                <TableHead>Input</TableHead>
                <TableHead>Expected answer</TableHead>
                <TableHead>Tools and sources</TableHead>
                <TableHead>Tags</TableHead>
                {!readOnly && <TableHead className="sr-only">Actions</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {examples.slice(offset, offset + PAGE_SIZE).map((example, index) => {
                const position = offset + index;
                return (
                  <TableRow key={position}>
                    <TableCell className="text-right text-muted-foreground tabular-nums">
                      {position + 1}
                    </TableCell>
                    <TableCell className="max-w-72">
                      <button
                        type="button"
                        className="block w-full truncate rounded-sm text-left underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
                        onClick={() => setEditing(position)}
                      >
                        {example.input}
                      </button>
                    </TableCell>
                    <TableCell className="max-w-64 truncate text-muted-foreground">
                      {example.expected_output ?? "–"}
                    </TableCell>
                    <TableCell className="max-w-48 truncate text-muted-foreground">
                      {expectations(example) || "–"}
                    </TableCell>
                    <TableCell>
                      <span className="flex gap-1">
                        {example.tags.map((tag, i) => (
                          <Badge key={i} variant="secondary">
                            {tag}
                          </Badge>
                        ))}
                      </span>
                    </TableCell>
                    {!readOnly && (
                      <TableCell className="text-right">
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          aria-label={`Remove example ${position + 1}`}
                          onClick={() => change(examples.filter((_, i) => i !== position))}
                        >
                          <Trash2 />
                        </Button>
                      </TableCell>
                    )}
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      <Pagination offset={offset} total={examples.length} onChange={setOffset} />
      {draft && (
        <div className="sticky bottom-0 mt-6 flex flex-wrap items-center gap-3 border-t bg-background py-4">
          <Button disabled={save.isPending} onClick={() => save.mutate()}>
            Save version {nextNumber}
          </Button>
          <Input
            aria-label="Version note"
            placeholder="What changed? (optional)"
            className="w-64"
            maxLength={500}
            value={note}
            onChange={(event) => setNote(event.target.value)}
          />
          <Button variant="ghost" disabled={save.isPending} onClick={onSaved}>
            Discard changes
          </Button>
          {save.error && <FieldError>{errorMessage(save.error)}</FieldError>}
        </div>
      )}
      {editing !== null && (
        <ExampleDialog
          example={editing === "new" ? undefined : examples[editing]}
          readOnly={readOnly}
          onClose={() => setEditing(null)}
          onSave={(example) =>
            change(
              editing === "new"
                ? [...examples, example]
                : examples.map((old, index) => (index === editing ? example : old)),
            )
          }
        />
      )}
      {importing && (
        <ImportDialog
          existing={examples.length}
          onClose={() => setImporting(false)}
          onImport={(imported, replace) =>
            change(replace ? imported : [...examples, ...imported])
          }
        />
      )}
    </>
  );
}
