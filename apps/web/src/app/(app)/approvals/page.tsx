"use client";

import { ShieldCheck } from "lucide-react";
import { useState } from "react";

import { APPROVAL_STATUS, ApprovalCard } from "@/components/approvals/approval-card";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import type { ApprovalStatus } from "@/lib/api";
import { useApprovals } from "@/lib/workflow-queries";

const STATUSES = [
  ...Object.entries(APPROVAL_STATUS).map(([value, { label }]) => ({ value, label })),
  { value: "all", label: "Any status" },
];

export default function ApprovalsPage() {
  const [status, setStatus] = useState("pending");
  const [offset, setOffset] = useState(0);
  const approvals = useApprovals(
    {
      status: status === "all" ? undefined : (status as ApprovalStatus),
      limit: PAGE_SIZE,
      offset,
    },
    { interval: 10_000 },
  );
  return (
    <>
      <PageHeader
        title="Approvals"
        description="Actions that wait for a person before they run."
        actions={
          <Picker
            aria-label="Status"
            className="w-52"
            value={status}
            onChange={(value) => {
              setStatus(value);
              setOffset(0);
            }}
            options={STATUSES}
          />
        }
      />
      {approvals.error ? (
        <ErrorState error={approvals.error} onRetry={() => void approvals.refetch()} />
      ) : !approvals.data ? (
        <ListSkeleton />
      ) : approvals.data.items.length === 0 ? (
        <EmptyState
          icon={ShieldCheck}
          title={status === "pending" ? "Nothing is waiting" : "No requests with this status"}
        >
          {status === "pending" &&
            "Requests appear here when a workflow reaches an approval step, or an agent wants to use a tool that needs one."}
        </EmptyState>
      ) : (
        <>
          <ul className="space-y-4">
            {approvals.data.items.map((approval) => (
              <li key={approval.id}>
                <ApprovalCard approval={approval} />
              </li>
            ))}
          </ul>
          <Pagination offset={offset} total={approvals.data.total} onChange={setOffset} />
        </>
      )}
    </>
  );
}
