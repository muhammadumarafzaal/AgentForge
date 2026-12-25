import type { components } from "./api-types";

type Schemas = components["schemas"];
export type Session = Schemas["SessionOut"];
export type Membership = Schemas["MembershipOut"];
export type Permission = Schemas["Permission"];
export type Role = Schemas["Role"];
export type Device = Schemas["DeviceOut"];
export type Project = Schemas["ProjectOut"];
export type Workspace = Schemas["WorkspaceOut"];
export type Member = Schemas["MemberOut"];
export type Invitation = Schemas["InvitationOut"];
export type CreatedInvitation = Schemas["InvitationCreatedOut"];
export type DataExport = Schemas["DataExportOut"];
export type AuditLog = Schemas["AuditLogOut"];
export type Provider = Schemas["ProviderOut"];
export type ProviderKind = Schemas["ProviderKind"];
export type ProviderKindInfo = Schemas["ProviderKindOut"];
export type CatalogModel = Schemas["ModelOut"];
export type Tool = Schemas["ToolOut"];
export type Agent = Schemas["AgentOut"];
export type AgentVersion = Schemas["VersionOut"];
export type AgentConfig = AgentVersion["config"];
export type Run = Schemas["RunOut"];
export type RunSummary = Schemas["RunSummaryOut"];
export type RunStatus = Schemas["RunStatus"];
export type Overview = Schemas["OverviewOut"];
export type Workflow = Schemas["WorkflowOut"];
export type WorkflowVersion = Schemas["WorkflowVersionOut"];
export type WorkflowDefinition = Schemas["WorkflowDefinition"];
export type WorkflowProblem = Schemas["Problem"];
export type WorkflowValidation = Schemas["ValidationOut"];
export type WorkflowRun = Schemas["WorkflowRunOut"];
export type WorkflowRunSummary = Schemas["WorkflowRunSummaryOut"];
export type NodeExecution = Schemas["NodeExecutionOut"];
export type NodeStatus = Schemas["NodeStatus"];
export type Approval = Schemas["ApprovalOut"];
export type ApprovalStatus = Schemas["ApprovalStatus"];
export type Page<T> = { items: T[]; total: number; limit: number; offset: number };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

const ORG_KEY = "agentforge.organization";
const listeners = new Set<() => void>();

/** The selected organization. Only an id: the server checks membership on every request. */
export const organizationStore = {
  get: () => (typeof window === "undefined" ? null : window.localStorage.getItem(ORG_KEY)),
  set(id: string) {
    window.localStorage.setItem(ORG_KEY, id);
    listeners.forEach((notify) => notify());
  },
  subscribe(notify: () => void) {
    listeners.add(notify);
    return () => void listeners.delete(notify);
  },
};

let refreshing: Promise<boolean> | null = null;

/** Many requests can fail with 401 at once; they share a single refresh. */
function refreshSession(): Promise<boolean> {
  refreshing ??= fetch("/api/v1/auth/refresh", {
    method: "POST",
    headers: { "X-AgentForge-Client": "web" },
  })
    .then((response) => response.ok)
    .catch(() => false)
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

async function toError(response: Response): Promise<ApiError> {
  const body = await response.json().catch(() => null);
  const error = body?.error;
  const detail = error?.details?.[0]?.message;
  return new ApiError(
    response.status,
    error?.code ?? "unknown",
    detail ? `${error.message} ${detail}` : (error?.message ?? "The server could not be reached."),
  );
}

export async function request(path: string, init: RequestInit = {}): Promise<Response> {
  const send = () => {
    const headers = new Headers(init.headers);
    headers.set("X-AgentForge-Client", "web");
    const organization = organizationStore.get();
    if (organization) headers.set("X-Organization-Id", organization);
    return fetch(`/api/v1${path}`, { ...init, headers });
  };
  let response = await send();
  const canRefresh = !["/auth/login", "/auth/register", "/auth/password/reset"].includes(path);
  if (response.status === 401 && canRefresh && (await refreshSession())) response = await send();
  if (!response.ok) throw await toError(response);
  return response;
}

async function json<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await request(path, {
    method,
    ...(body !== undefined && {
      body: JSON.stringify(body),
      headers: { "Content-Type": "application/json" },
    }),
  });
  return response.status === 204 ? (undefined as T) : response.json();
}

export const api = {
  get: <T>(path: string) => json<T>(path),
  post: <T = void>(path: string, body?: unknown) => json<T>(path, "POST", body),
  patch: <T = void>(path: string, body: unknown) => json<T>(path, "PATCH", body),
  put: <T = void>(path: string, body: unknown) => json<T>(path, "PUT", body),
  delete: (path: string) => json<void>(path, "DELETE"),
};

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}
