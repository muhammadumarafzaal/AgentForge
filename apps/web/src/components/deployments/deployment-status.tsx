import { CircleCheck, CirclePause } from "lucide-react";

import { StatusText } from "@/components/status-text";
import type { Deployment } from "@/lib/deployments";

export function DeploymentStatus({ status }: { status: Deployment["status"] }) {
  return status === "active" ? (
    <StatusText icon={CircleCheck} tone="success">Active</StatusText>
  ) : (
    <StatusText icon={CirclePause} tone="muted">Paused</StatusText>
  );
}
