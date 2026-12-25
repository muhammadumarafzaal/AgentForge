"use client";

import { ArrowRight } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Picker } from "@/components/picker";
import { buttonVariants } from "@/components/ui/button";
import {
  isActive,
  LIST_LIMIT,
  useExperiments,
  variantName,
  type Experiment,
} from "@/lib/evaluation";
import { cn } from "cn";

/** Offers every finished result on the same version of the dataset. */
export function CompareForm({ experiment }: { experiment: Experiment }) {
  const experiments = useExperiments(
    `dataset_version_id=${experiment.dataset_version_id}&limit=${LIST_LIMIT}`,
  );
  const options = (experiments.data?.items ?? [])
    .filter((e) => !isActive(e.status))
    .flatMap((e) =>
      e.variants.map((variant) => ({
        value: variant.id,
        label: `${variantName(variant)} · ${e.id === experiment.id ? "this experiment" : e.name}`,
      })),
    );
  const [first, second] = experiment.variants;
  const others = options.filter((o) => !experiment.variants.some((v) => v.id === o.value));
  const [choice, setChoice] = useState<{ baseline?: string; candidate?: string }>({});
  const baseline = choice.baseline ?? (second ? first.id : (others[0]?.value ?? ""));
  const candidate = choice.candidate ?? (second ?? first).id;
  if (options.length < 2)
    return (
      <p className="text-sm text-muted-foreground">
        To compare, start another experiment on version {experiment.dataset_version} of this dataset,
        or one with two agent versions.
      </p>
    );
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Picker
        aria-label="Baseline"
        className="w-72"
        value={baseline || null}
        onChange={(value) => setChoice({ baseline: value, candidate })}
        options={options}
      />
      <ArrowRight className="size-4 text-muted-foreground" aria-hidden />
      <Picker
        aria-label="Candidate"
        className="w-72"
        value={candidate}
        onChange={(value) => setChoice({ baseline, candidate: value })}
        options={options}
      />
      {baseline && baseline !== candidate ? (
        <Link
          href={`/evaluation/compare?baseline=${baseline}&candidate=${candidate}`}
          className={cn(buttonVariants({ variant: "outline" }))}
        >
          Compare
        </Link>
      ) : (
        <p className="text-sm text-muted-foreground">Choose two different ones.</p>
      )}
    </div>
  );
}
