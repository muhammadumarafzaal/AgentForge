"use client";

import { Choice, MODES } from "@/components/observability/trace-filters";
import { Picker } from "@/components/picker";
import type { Period } from "@/lib/observability";
import { useProjects } from "@/lib/queries";
import { useFilters } from "@/lib/use-filters";

const DAYS = [
  { value: "7", label: "Last 7 days" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
];

/** What analytics and errors look at. Kept in the address, like the filters for traces. */
export function usePeriod(): { period: Period; picker: React.ReactNode } {
  const { params, change } = useFilters();
  const projects = useProjects();
  const requested = params.get("days");
  const period = {
    days: DAYS.some(({ value }) => value === requested) ? requested! : "7",
    project_id: params.get("project_id"),
    mock: params.get("mock"),
  };
  return {
    period,
    picker: (
      <div className="mb-6 flex flex-wrap gap-2">
        <Picker
          aria-label="Period"
          className="w-36"
          value={period.days}
          onChange={(days) => change({ days })}
          options={DAYS}
        />
        <Choice
          label="Project"
          any="All projects"
          className="w-44"
          value={period.project_id}
          onChange={(project_id) => change({ project_id })}
          options={(projects.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))}
        />
        <Choice
          label="Mock or real"
          any="Mock and real"
          className="w-44"
          value={period.mock}
          onChange={(mock) => change({ mock })}
          options={MODES}
        />
      </div>
    ),
  };
}

/** The address of the traces behind a number. */
export function tracesHref(period: Period, filters: Record<string, string>): string {
  const query = new URLSearchParams({ range: `${period.days}d`, ...filters });
  if (period.project_id) query.set("project_id", period.project_id);
  if (period.mock) query.set("mock", period.mock);
  return `/observability?${query}`;
}
