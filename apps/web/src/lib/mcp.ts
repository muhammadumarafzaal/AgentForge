import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type Page } from "./api";
import type { components } from "./api-types";

type Schemas = components["schemas"];
export type McpServer = Schemas["McpServerOut"];
export type McpToolSummary = Schemas["McpToolSummaryOut"];
export type McpTool = Schemas["McpToolOut"];
export type McpTrial = Schemas["McpTrialOut"];
export type ApprovalPolicy = Schemas["ApprovalPolicy"];
type StdioOption = Schemas["StdioOptionOut"];

export const TOOL_LIMIT = 100;

const whileChecking = (servers: McpServer[]) => (servers.some((s) => s.checking) ? 1000 : false);

export const useMcpServers = () =>
  useQuery({
    queryKey: ["mcp", "servers"],
    queryFn: () => api.get<McpServer[]>("/mcp-servers"),
    refetchInterval: ({ state }) => whileChecking(state.data ?? []),
  });

export const useMcpServer = (id: string) =>
  useQuery({
    queryKey: ["mcp", "servers", id],
    queryFn: () => api.get<McpServer>(`/mcp-servers/${id}`),
    refetchInterval: ({ state }) => whileChecking(state.data ? [state.data] : []),
  });

export const useStdioOptions = () =>
  useQuery({
    queryKey: ["mcp", "stdio-options"],
    queryFn: () => api.get<StdioOption[]>("/mcp-servers/stdio-options"),
    staleTime: Infinity,
  });

export const useServerTools = (server: McpServer) =>
  useQuery({
    // A finished discovery changes the key, so its tools are loaded without a reload.
    queryKey: ["mcp", "tools", server.id, server.last_discovered_at],
    queryFn: () =>
      api.get<Page<McpToolSummary>>(`/mcp-tools?server_id=${server.id}&limit=${TOOL_LIMIT}`),
    placeholderData: keepPreviousData,
  });

/** Tools that agents of a project may use now. */
export const useProjectTools = (projectId: string) =>
  useQuery({
    queryKey: ["mcp", "project-tools", projectId],
    queryFn: () =>
      api.get<Page<McpToolSummary>>(`/mcp-tools?project_id=${projectId}&limit=${TOOL_LIMIT}`),
    enabled: projectId !== "",
  });

export const mcpToolQuery = (id: string) => ({
  queryKey: ["mcp", "tool", id],
  queryFn: () => api.get<McpTool>(`/mcp-tools/${id}`),
});

export function useInvalidateMcp() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: ["mcp"] });
}
