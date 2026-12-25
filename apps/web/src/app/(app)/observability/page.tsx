"use client";

import { Suspense } from "react";

import { Analytics } from "@/components/observability/analytics";
import { Errors } from "@/components/observability/errors";
import { RetentionButton } from "@/components/observability/retention";
import { TraceList } from "@/components/observability/trace-list";
import { ListSkeleton, PageHeader } from "@/components/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useRetention } from "@/lib/observability";
import { useFilters } from "@/lib/use-filters";

const TABS = [
  { value: "traces", label: "Traces", content: <TraceList /> },
  { value: "analytics", label: "Analytics", content: <Analytics /> },
  { value: "errors", label: "Errors", content: <Errors /> },
];

function Observability() {
  const { params, change } = useFilters();
  const retention = useRetention().data;
  const requested = params.get("tab");
  const tab = TABS.some(({ value }) => value === requested) ? requested! : "traces";
  return (
    <>
      <PageHeader
        title="Observability"
        description={
          retention &&
          (retention.days === null
            ? "What every run did. Runs are kept until somebody deletes them."
            : `What every run did. Finished runs are kept for ${retention.days} ${
                retention.days === 1 ? "day" : "days"
              }.`)
        }
        actions={<RetentionButton />}
      />
      <Tabs value={tab} onValueChange={(value: string) => change({ tab: value })}>
        <TabsList variant="line" className="mb-6 w-full justify-start overflow-x-auto border-b">
          {TABS.map(({ value, label }) => (
            <TabsTrigger key={value} value={value}>
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        {TABS.map(({ value, content }) => (
          <TabsContent key={value} value={value}>
            {content}
          </TabsContent>
        ))}
      </Tabs>
    </>
  );
}

export default function ObservabilityPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <Observability />
    </Suspense>
  );
}
