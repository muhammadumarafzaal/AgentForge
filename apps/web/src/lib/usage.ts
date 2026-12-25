import { useQuery } from "@tanstack/react-query";

import { api } from "./api";
import type { components } from "./api-types";
import { formatNumber } from "./format";

type Schemas = components["schemas"];
export type Usage = Schemas["UsageOut"];
export type UsageLimit = Schemas["LimitOut"];
export type LimitName = Schemas["LimitName"];

type LimitInfo = { used: string; limit: string; unit: "count" | "usd" };

/** How the used amount and the limit itself are called. */
export const LIMITS: Record<LimitName, LimitInfo> = {
  max_concurrent_runs: {
    used: "Runs at the same time",
    limit: "Runs at the same time",
    unit: "count",
  },
  max_daily_runs: { used: "Runs today", limit: "Runs per day", unit: "count" },
  max_monthly_runs: { used: "Runs this month", limit: "Runs per month", unit: "count" },
  max_monthly_tokens: { used: "Tokens this month", limit: "Tokens per month", unit: "count" },
  max_monthly_cost_usd: { used: "Cost this month", limit: "US dollars per month", unit: "usd" },
};

const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

export function formatAmount(name: LimitName, value: string): string {
  const amount = Number(value);
  if (LIMITS[name].unit === "count") return formatNumber(amount);
  return amount > 0 && amount < 0.01 ? "<$0.01" : dollars.format(amount);
}

const resetTime = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  timeZoneName: "short",
});
export const formatReset = (iso: string) => resetTime.format(new Date(iso));

export type Level = "ok" | "warning" | "reached";

export const level = (percent: number | null): Level =>
  percent === null || percent < 80 ? "ok" : percent < 100 ? "warning" : "reached";

export const useUsage = () =>
  useQuery({
    queryKey: ["usage"],
    queryFn: () => api.get<Usage>("/usage"),
    refetchInterval: 30_000,
  });

export const useUsageAlerts = () =>
  useQuery({
    queryKey: ["usage", "alerts"],
    queryFn: () => api.get<UsageLimit[]>("/usage/alerts"),
    refetchInterval: 60_000,
  });
