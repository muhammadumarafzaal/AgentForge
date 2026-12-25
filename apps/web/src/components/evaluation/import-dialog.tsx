"use client";

import { useMutation } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { errorMessage } from "@/lib/api";
import { previewImport, type Example } from "@/lib/evaluation";
import { formatNumber } from "@/lib/format";

const SHOWN = 5;
const examples = (count: number) => `${formatNumber(count)} ${count === 1 ? "example" : "examples"}`;

/** Reads a file and shows what is in it. The rows become part of the draft. */
export function ImportDialog({
  existing,
  onImport,
  onClose,
}: {
  existing: number;
  onImport: (examples: Example[], replace: boolean) => void;
  onClose: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [replace, setReplace] = useState(false);
  const preview = useMutation({ mutationFn: previewImport });
  const found = preview.data;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Import examples</DialogTitle>
          <DialogDescription>
            A CSV file with a header, a JSON list or JSON lines, up to 5 MB. The columns are input,
            expected_output, expected_tools, expected_sources, tags and metadata. Only input is
            required.
          </DialogDescription>
        </DialogHeader>
        <div className="flex min-w-0 flex-wrap items-center gap-3">
          <Button
            type="button"
            variant="outline"
            disabled={preview.isPending}
            onClick={() => input.current?.click()}
          >
            <Upload aria-hidden /> {preview.variables ? "Choose another file" : "Choose a file"}
          </Button>
          <input
            ref={input}
            type="file"
            hidden
            accept=".csv,.json,.jsonl,.ndjson"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) preview.mutate(file);
              // Choosing the same file again, after it was corrected, has to work.
              event.target.value = "";
            }}
          />
          {preview.variables && (
            <span className="min-w-0 truncate text-sm text-muted-foreground">
              {preview.variables.name}
            </span>
          )}
        </div>
        <div aria-live="polite" className="min-w-0 space-y-4">
          {preview.isPending && <p className="text-sm text-muted-foreground">Reading the file…</p>}
          {preview.error && (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(preview.error)}
            </p>
          )}
          {found && (
            <>
              <p className="text-sm">
                {examples(found.examples.length)} can be imported.
                {found.invalid_rows > 0 && (
                  <span className="text-destructive">
                    {" "}
                    {formatNumber(found.invalid_rows)}{" "}
                    {found.invalid_rows === 1 ? "row has" : "rows have"} a problem and will be left
                    out.
                  </span>
                )}
              </p>
              {found.errors.length > 0 && (
                <ul
                  aria-label="Problems"
                  className="max-h-40 space-y-1 overflow-y-auto rounded-lg border border-destructive/40 p-3 text-sm"
                >
                  {found.errors.map((error, index) => (
                    <li key={index}>
                      <span className="font-medium">Row {error.row}</span>
                      {error.field && <span className="font-mono text-[13px]"> {error.field}</span>}
                      : {error.message}
                    </li>
                  ))}
                </ul>
              )}
              {found.examples.length > 0 && (
                <div className="rounded-lg border">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Input</TableHead>
                        <TableHead>Expected answer</TableHead>
                        <TableHead>Tags</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {found.examples.slice(0, SHOWN).map((example, index) => (
                        <TableRow key={index}>
                          <TableCell className="max-w-56 truncate">{example.input}</TableCell>
                          <TableCell className="max-w-56 truncate text-muted-foreground">
                            {example.expected_output ?? "–"}
                          </TableCell>
                          <TableCell className="max-w-32 truncate text-muted-foreground">
                            {example.tags.join(", ") || "–"}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                  {found.examples.length > SHOWN && (
                    <p className="border-t px-2 py-2 text-sm text-muted-foreground">
                      And {examples(found.examples.length - SHOWN)} more.
                    </p>
                  )}
                </div>
              )}
              {existing > 0 && found.examples.length > 0 && (
                <Label className="font-normal">
                  <Checkbox checked={replace} onCheckedChange={(on) => setReplace(on)} />
                  Replace the {examples(existing)} in the table
                </Label>
              )}
            </>
          )}
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="button"
            disabled={!found || found.examples.length === 0}
            onClick={() => {
              onImport(found!.examples, replace);
              onClose();
            }}
          >
            {found && found.examples.length > 0
              ? `Import ${examples(found.examples.length)}`
              : "Import"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
