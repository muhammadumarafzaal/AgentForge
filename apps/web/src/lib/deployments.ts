import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type AgentVersion, type Page, type RunSummary } from "./api";
import type { components } from "./api-types";

type Schemas = components["schemas"];
export type Deployment = Schemas["DeploymentOut"];
export type Revision = Schemas["RevisionOut"];
export type ApiKey = Schemas["ApiKeyOut"];
export type CreatedApiKey = Schemas["ApiKeyCreatedOut"];
export type ApiKeyScope = Schemas["ApiKeyScope"];
export type Webhook = Schemas["WebhookOut"];
export type WebhookWithSecret = Schemas["WebhookSecretOut"];
export type WebhookEvent = Schemas["WebhookEvent"];
export type Delivery = Schemas["DeliveryOut"];

export const LIST_LIMIT = 100;

export const useDeployments = (params: string) =>
  useQuery({
    queryKey: ["deployments", "list", params],
    queryFn: () => api.get<Page<Deployment>>(`/deployments?${params}`),
    placeholderData: keepPreviousData,
  });

export const useDeployment = (id: string) =>
  useQuery({
    queryKey: ["deployments", id],
    queryFn: () => api.get<Deployment>(`/deployments/${id}`),
  });

export const useRevisions = (id: string) =>
  useQuery({
    queryKey: ["deployments", id, "revisions"],
    queryFn: () => api.get<Page<Revision>>(`/deployments/${id}/revisions?limit=${LIST_LIMIT}`),
  });

export const useDeploymentRuns = (id: string, offset: number, limit: number) =>
  useQuery({
    queryKey: ["runs", "deployment", id, offset],
    queryFn: () =>
      api.get<Page<RunSummary>>(
        `/agent-runs?deployment_id=${id}&limit=${limit}&offset=${offset}`,
      ),
    placeholderData: keepPreviousData,
    refetchInterval: 5000,
  });

export const useAgentVersions = (agentId: string) =>
  useQuery({
    queryKey: ["agents", agentId, "versions"],
    queryFn: () => api.get<Page<AgentVersion>>(`/agents/${agentId}/versions?limit=${LIST_LIMIT}`),
    enabled: agentId !== "",
  });

export const agentVersionQuery = (id: string | undefined) => ({
  queryKey: ["agent-version", id],
  queryFn: () => api.get<AgentVersion>(`/agent-versions/${id}`),
  enabled: id !== undefined,
  staleTime: Infinity, // Versions never change.
});

/** Keys that can call the deployment, including those for every deployment. */
export const useApiKeys = (deploymentId: string) =>
  useQuery({
    queryKey: ["api-keys", deploymentId],
    queryFn: () =>
      api.get<Page<ApiKey>>(`/api-keys?deployment_id=${deploymentId}&limit=${LIST_LIMIT}`),
  });

export const useWebhooks = (deploymentId: string) =>
  useQuery({
    queryKey: ["webhooks", deploymentId],
    queryFn: () => api.get<Webhook[]>(`/webhooks?deployment_id=${deploymentId}`),
  });

export const useDeliveries = (webhookId: string, limit: number) =>
  useQuery({
    queryKey: ["webhooks", "deliveries", webhookId],
    queryFn: () => api.get<Page<Delivery>>(`/webhooks/${webhookId}/deliveries?limit=${limit}`),
    refetchInterval: ({ state }) =>
      state.data?.items.some((d) => d.status === "pending") ? 2000 : false,
  });

export function useInvalidate(...keys: string[]) {
  const queryClient = useQueryClient();
  return () =>
    Promise.all(keys.map((key) => queryClient.invalidateQueries({ queryKey: [key] })));
}

/** An address for a deployment, from its name. */
export const slugify = (name: string) =>
  name
    .normalize("NFKD")
    .toLowerCase()
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .slice(0, 63)
    .replace(/^-+|-+$/g, "");

export type KeyState = "active" | "expired" | "revoked";

export function keyState(
  key: Pick<ApiKey, "expires_at" | "revoked_at">,
  now = Date.now(),
): KeyState {
  if (key.revoked_at) return "revoked";
  return key.expires_at && Date.parse(key.expires_at) <= now ? "expired" : "active";
}
