import { useQuery } from "@tanstack/react-query";

import {
  api,
  type Agent,
  type CatalogModel,
  type Page,
  type Project,
  type Provider,
  type ProviderKindInfo,
  type Tool,
  type Workspace,
} from "./api";

export const useProjects = () =>
  useQuery({
    queryKey: ["projects"],
    queryFn: () => api.get<Page<Project>>("/projects?limit=100"),
  });

export const useWorkspaces = () =>
  useQuery({ queryKey: ["workspaces"], queryFn: () => api.get<Workspace[]>("/workspaces") });

export const useProviders = () =>
  useQuery({ queryKey: ["providers"], queryFn: () => api.get<Provider[]>("/providers") });

export const useProviderKinds = () =>
  useQuery({
    queryKey: ["provider-kinds"],
    queryFn: () => api.get<ProviderKindInfo[]>("/providers/kinds"),
    staleTime: Infinity,
  });

export const useModels = () =>
  useQuery({ queryKey: ["models"], queryFn: () => api.get<CatalogModel[]>("/models") });

export const useTools = () =>
  useQuery({
    queryKey: ["tools"],
    queryFn: () => api.get<Tool[]>("/tools"),
    staleTime: Infinity,
  });

export const useAgent = (id: string) =>
  useQuery({ queryKey: ["agents", id], queryFn: () => api.get<Agent>(`/agents/${id}`) });
