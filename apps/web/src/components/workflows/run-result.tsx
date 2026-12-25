"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { RotateCw, Square } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { PendingApprovals } from "@/components/approvals/approval-card";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { api, ApiError, errorMessage, type WorkflowRun } from "@/lib/api";
import { useSession } from "@/lib/session";

export const show = (value: unknown) =>
  typeof value === "string" ? value : JSON.stringify(value, null, 2);

/** Stop an unfinished run, or continue one that failed or lost its worker. */
export function RunActions({ run }: { run: WorkflowRun }) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const [question, setQuestion] = useState<string | null>(null);
  const onSettled = () => {
    void queryClient.invalidateQueries({ queryKey: ["workflow-runs"] });
    void queryClient.invalidateQueries({ queryKey: ["approvals"] });
  };
  const cancel = useMutation({
    mutationFn: () => api.post(`/workflow-runs/${run.id}/cancel`),
    onError: (error) => toast.error(errorMessage(error)),
    onSettled,
  });
  const resume = useMutation({
    mutationFn: (repeat_interrupted: boolean) =>
      api.post(`/workflow-runs/${run.id}/resume`, { repeat_interrupted }),
    onError: (error) => {
      if (error instanceof ApiError && error.code === "confirm_repeat") setQuestion(error.message);
      else toast.error(errorMessage(error));
    },
    onSettled,
  });
  if (!can("agents:run")) return null;
  const resumable = run.status === "failed" || run.stalled;
  return (
    <>
      {!run.finished_at && (
        <Button
          variant="outline"
          size="sm"
          disabled={cancel.isPending}
          onClick={() => cancel.mutate()}
        >
          <Square aria-hidden /> Stop run
        </Button>
      )}
      {resumable && (
        <Button
          variant="outline"
          size="sm"
          disabled={resume.isPending}
          onClick={() => resume.mutate(false)}
        >
          <RotateCw aria-hidden /> Resume
        </Button>
      )}
      <AlertDialog open={question !== null} onOpenChange={(open) => !open && setQuestion(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Run the interrupted step again?</AlertDialogTitle>
            <AlertDialogDescription>{question}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                setQuestion(null);
                resume.mutate(true);
              }}
            >
              Run it again
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

/** What a run needs from the reader, and what came out of it. */
export function RunResult({ run }: { run: WorkflowRun }) {
  return (
    <>
      {run.stalled && (
        <p role="alert" className="rounded-lg border border-warning/40 p-4 text-sm text-warning">
          The worker of this run stopped responding. Another one continues it after a while, or you
          can resume it now.
        </p>
      )}
      {run.error_message && (
        <div role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm">
          <p className="break-words text-destructive">{run.error_message}</p>
          <p className="mt-1 font-mono text-xs text-muted-foreground">{run.error_code}</p>
        </div>
      )}
      {run.status === "waiting_approval" && <PendingApprovals run={{ workflow_run_id: run.id }} />}
      {run.output_hidden && (
        <p className="rounded-lg border p-4 text-sm text-muted-foreground">
          The output and step data of this run are hidden. It used documents or personal memory that
          you may not read.
        </p>
      )}
      {run.status === "succeeded" && !run.output_hidden && (
        <section aria-label="Output">
          <h3 className="mb-2 text-sm font-medium">Output</h3>
          <pre className="max-h-96 overflow-auto rounded-lg border bg-card p-3 font-sans text-sm leading-relaxed break-words whitespace-pre-wrap">
            {run.output === "" || run.output === null ? "The workflow returned nothing." : show(run.output)}
          </pre>
        </section>
      )}
    </>
  );
}
