"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Ban, Check, CircleCheck, CircleX, Clock, Hourglass, X } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";

import { Payload } from "@/components/runs/run-steps";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { api, errorMessage, type Approval, type ApprovalStatus } from "@/lib/api";
import { formatDate, formatRelative } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useApprovals, type ApprovalFilter } from "@/lib/workflow-queries";
import { cn } from "cn";

export const APPROVAL_STATUS = {
  pending: { label: "Waiting for a decision", icon: Hourglass, tone: "text-warning" },
  approved: { label: "Approved", icon: CircleCheck, tone: "text-success" },
  rejected: { label: "Rejected", icon: CircleX, tone: "text-destructive" },
  expired: { label: "Expired", icon: Clock, tone: "text-muted-foreground" },
  cancelled: { label: "Withdrawn", icon: Ban, tone: "text-muted-foreground" },
} as const satisfies Record<ApprovalStatus, unknown>;

const show = (value: unknown) =>
  typeof value === "string" ? value : JSON.stringify(value, null, 2);

const LABELS: Record<string, string> = {
  tool: "Tool",
  arguments: "Arguments",
  agent: "Agent",
  agent_version_id: "Agent version",
  input: "Message",
};

/** Everything the approval covers. Only secrets are redacted, and nothing is shortened. */
function ActionDetails({ approval }: { approval: Approval }) {
  if (!approval.action)
    return (
      <p className="text-sm text-muted-foreground">
        The details are hidden, because this run used documents or personal memory that you may not
        read.
      </p>
    );
  const { message, next, ...own } = approval.action;
  const action = approval.kind === "tool_call" ? own : (next as Record<string, unknown> | undefined);
  return (
    <>
      {typeof message === "string" && message && (
        <p className="text-sm leading-relaxed break-words whitespace-pre-wrap">{message}</p>
      )}
      {action ? (
        <section className="rounded-md border bg-muted/40 px-3 py-2">
          <h4 className="mb-2 text-xs font-medium">Approving runs exactly this</h4>
          <dl className="space-y-2">
            {Object.entries(action).map(([key, value]) => (
              <Payload key={key} label={LABELS[key] ?? key} value={show(value)} />
            ))}
          </dl>
        </section>
      ) : (
        <p className="text-sm text-muted-foreground">
          Approving continues the workflow. The next step is not a tool or an agent.
        </p>
      )}
    </>
  );
}

export function ApprovalCard({
  approval,
  linkToRun = true,
}: {
  approval: Approval;
  linkToRun?: boolean;
}) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const [comment, setComment] = useState("");
  const commentId = useId();
  const decide = useMutation({
    mutationFn: (approved: boolean) =>
      api.post<Approval>(`/approvals/${approval.id}/decision`, { approved, comment }),
    onSuccess: ({ status }) => toast.success(status === "approved" ? "Approved" : "Rejected"),
    onError: (error) => toast.error(errorMessage(error)),
    onSettled: () => {
      for (const key of ["approvals", "workflow-runs", "runs"])
        void queryClient.invalidateQueries({ queryKey: [key] });
    },
  });
  const { label, icon: Icon, tone } = APPROVAL_STATUS[approval.status];
  const pending = approval.status === "pending";
  const run = approval.workflow_run_id
    ? `/workflows/runs/${approval.workflow_run_id}`
    : `/runs/${approval.agent_run_id}`;
  return (
    <article aria-label={approval.title} className="space-y-3 rounded-lg border bg-card p-4">
      <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <h3 className="min-w-0 font-medium break-words">{approval.title}</h3>
        <span className={cn("inline-flex items-center gap-1.5 text-sm", tone)}>
          <Icon className="size-4" aria-hidden /> {label}
        </span>
      </header>
      <p className="text-xs text-muted-foreground">
        Requested {formatRelative(approval.created_at)}
        {approval.requested_by && ` for ${approval.requested_by}`}
        {pending && `, expires ${formatDate(approval.expires_at)}`}
        {linkToRun && (
          <>
            {" · "}
            <Link href={run} className="underline underline-offset-4 hover:text-foreground">
              Open the run
            </Link>
          </>
        )}
      </p>
      <ActionDetails approval={approval} />
      {approval.decided_by && (
        <p className="text-sm text-muted-foreground">
          {label} by {approval.decided_by}
          {approval.decided_at && ` on ${formatDate(approval.decided_at)}`}
          {approval.comment && `: ${approval.comment}`}
        </p>
      )}
      {pending &&
        (can("approvals:decide") ? (
          <div className="space-y-2">
            <Label htmlFor={commentId}>Comment (optional)</Label>
            <Textarea
              id={commentId}
              className="min-h-16"
              maxLength={1000}
              value={comment}
              onChange={(event) => setComment(event.target.value)}
            />
            <div className="flex gap-2">
              <Button disabled={decide.isPending} onClick={() => decide.mutate(true)}>
                <Check aria-hidden /> Approve
              </Button>
              <Button
                variant="outline"
                disabled={decide.isPending}
                onClick={() => decide.mutate(false)}
              >
                <X aria-hidden /> Reject
              </Button>
            </div>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">An owner or admin has to decide.</p>
        ))}
    </article>
  );
}

/** The open requests of one run, to be decided in place. */
export function PendingApprovals({
  run,
}: {
  run: Pick<ApprovalFilter, "agent_run_id" | "workflow_run_id">;
}) {
  const approvals = useApprovals({ ...run, status: "pending" }, { interval: 5000 });
  return approvals.data?.items.map((approval) => (
    <ApprovalCard key={approval.id} approval={approval} linkToRun={false} />
  ));
}
