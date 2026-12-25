import {
  Ban,
  CircleCheck,
  CircleDashed,
  CircleHelp,
  CirclePause,
  CircleX,
  Equal,
  FlaskConical,
  Hourglass,
  LoaderCircle,
  TrendingDown,
  TrendingUp,
  Unplug,
} from "lucide-react";

import { MockBadge } from "@/components/run-status";
import { StatusText } from "@/components/status-text";
import type { ExperimentSummary, ResultStatus, Verdict } from "@/lib/evaluation";

const EXPERIMENT = {
  queued: { label: "Queued", icon: CircleDashed, tone: "muted" },
  running: { label: "Running", icon: LoaderCircle, tone: "running" },
  paused: { label: "Paused", icon: CirclePause, tone: "warning" },
  completed: { label: "Completed", icon: CircleCheck, tone: "success" },
  failed: { label: "Failed", icon: CircleX, tone: "danger" },
  cancelled: { label: "Cancelled", icon: Ban, tone: "muted" },
} as const;

export function ExperimentStatusLabel({
  experiment,
}: {
  experiment: Pick<ExperimentSummary, "status" | "stalled">;
}) {
  const { label, icon, tone } = experiment.stalled
    ? ({ label: "Interrupted", icon: Unplug, tone: "warning" } as const)
    : EXPERIMENT[experiment.status];
  return (
    <StatusText icon={icon} tone={tone}>
      {label}
    </StatusText>
  );
}

const RESULT = {
  pending: { label: "Waiting", icon: CircleDashed, tone: "muted" },
  running: { label: "Running", icon: LoaderCircle, tone: "running" },
  succeeded: { label: "Answered", icon: CircleCheck, tone: "success" },
  failed: { label: "Failed", icon: CircleX, tone: "danger" },
  needs_approval: { label: "Needs approval", icon: Hourglass, tone: "warning" },
  cancelled: { label: "Cancelled", icon: Ban, tone: "muted" },
} as const;

export function ResultStatusLabel({ status }: { status: ResultStatus }) {
  const { label, icon, tone } = RESULT[status];
  return (
    <StatusText icon={icon} tone={tone}>
      {label}
    </StatusText>
  );
}

const VERDICT = {
  improved: { label: "Improved", icon: TrendingUp, tone: "success" },
  regressed: { label: "Regressed", icon: TrendingDown, tone: "danger" },
  inconclusive: { label: "No clear difference", icon: Equal, tone: "muted" },
  too_few: { label: "Too few examples", icon: CircleHelp, tone: "muted" },
  mock: { label: "Mock, no verdict", icon: FlaskConical, tone: "warning" },
} as const;

export function VerdictLabel({ verdict }: { verdict: Verdict }) {
  const { label, icon, tone } = VERDICT[verdict];
  return (
    <StatusText icon={icon} tone={tone}>
      {label}
    </StatusText>
  );
}

export function GateLabel({ passed }: { passed: boolean }) {
  return passed ? (
    <StatusText icon={CircleCheck} tone="success">
      Passed
    </StatusText>
  ) : (
    <StatusText icon={CircleX} tone="danger">
      Not passed
    </StatusText>
  );
}

export function MockNotice() {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-warning/40 p-4 text-sm">
      <MockBadge />
      <p>
        Some of these numbers come from the mock provider, which calls no model. They show that the
        experiment works, and nothing about quality.
      </p>
    </div>
  );
}
