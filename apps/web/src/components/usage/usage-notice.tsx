"use client";

import { CircleAlert } from "lucide-react";
import Link from "next/link";

import { LIMITS, useUsageAlerts } from "@/lib/usage";

/** Tells everyone in the organization when a limit is nearly or fully used. */
export function UsageNotice() {
  const { data } = useUsageAlerts();
  if (!data?.length) return null;
  const reached = data.filter((limit) => (limit.percent ?? 0) >= 100);
  const names = (reached.length ? reached : data)
    .map(({ name }) => LIMITS[name].used.toLowerCase())
    .join(", ");
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b bg-card px-4 py-2 text-sm md:px-8"
    >
      <CircleAlert
        className={`size-4 shrink-0 ${reached.length ? "text-destructive" : "text-warning"}`}
        aria-hidden
      />
      <p className="min-w-0 flex-1 basis-56">
        {reached.length
          ? `Limit reached: ${names}. New runs are refused.`
          : `At least 80 percent used: ${names}.`}
      </p>
      <Link href="/usage" className="font-medium underline underline-offset-4">
        View usage
      </Link>
    </div>
  );
}
