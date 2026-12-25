"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { DatasetList } from "@/components/evaluation/dataset-list";
import { EvaluatorList } from "@/components/evaluation/evaluator-list";
import { ExperimentList } from "@/components/evaluation/experiment-list";
import { ReviewQueue } from "@/components/evaluation/review-queue";
import { ListSkeleton, PageHeader } from "@/components/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useSession } from "@/lib/session";

function EvaluationLab() {
  const router = useRouter();
  const params = useSearchParams();
  const { can } = useSession();
  const review = can("evaluations:write");
  const experiment = params.get("experiment");
  const tab = params.get("tab") ?? "experiments";
  return (
    <>
      <PageHeader title="Evaluation Lab" />
      <Tabs
        value={tab}
        onValueChange={(value) => router.replace(`/evaluation?tab=${value}`, { scroll: false })}
      >
        <TabsList variant="line" className="mb-6 w-full justify-start overflow-x-auto border-b">
          <TabsTrigger value="experiments">Experiments</TabsTrigger>
          <TabsTrigger value="datasets">Datasets</TabsTrigger>
          <TabsTrigger value="evaluators">Evaluators</TabsTrigger>
          {review && <TabsTrigger value="review">Review</TabsTrigger>}
        </TabsList>
        <TabsContent value="experiments">
          <ExperimentList />
        </TabsContent>
        <TabsContent value="datasets">
          <DatasetList />
        </TabsContent>
        <TabsContent value="evaluators">
          <EvaluatorList />
        </TabsContent>
        {review && (
          <TabsContent value="review">
            <ReviewQueue key={experiment} experimentId={experiment} />
          </TabsContent>
        )}
      </Tabs>
    </>
  );
}

export default function EvaluationPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <EvaluationLab />
    </Suspense>
  );
}
