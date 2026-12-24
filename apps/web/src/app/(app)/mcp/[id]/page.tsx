"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Search, Wrench } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";

import { ConfirmButton } from "@/components/confirm-button";
import { ServerHealth } from "@/components/mcp/labels";
import { ServerForm } from "@/components/mcp/server-form";
import { ToolRow } from "@/components/mcp/tool-panel";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { api, errorMessage } from "@/lib/api";
import { formatDate } from "@/lib/format";
import {
  TOOL_LIMIT,
  useInvalidateMcp,
  useMcpServer,
  useServerTools,
  type McpServer,
} from "@/lib/mcp";
import { useSession } from "@/lib/session";

function useServerAction(path: string) {
  const invalidate = useInvalidateMcp();
  return useMutation({
    mutationFn: () => api.post(path),
    onSuccess: () => invalidate(),
    onError: (error) => toast.error(errorMessage(error)),
  });
}

function Actions({ server }: { server: McpServer }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const invalidate = useInvalidateMcp();
  const [editing, setEditing] = useState(false);
  const test = useServerAction(`/mcp-servers/${server.id}/test`);
  const discover = useServerAction(`/mcp-servers/${server.id}/discover`);
  const busy = server.checking || test.isPending || discover.isPending;
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.patch(`/mcp-servers/${server.id}`, { enabled }),
    onSuccess: () => invalidate(),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const remove = useMutation({
    mutationFn: () => api.delete(`/mcp-servers/${server.id}`),
    onSuccess: () => {
      // This page still shows the server, so its queries must not be sent again.
      void queryClient.invalidateQueries({ queryKey: ["mcp"], refetchType: "none" });
      router.push("/mcp");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  return (
    <div className="mb-6 flex flex-wrap items-center gap-2">
      <Button size="sm" disabled={busy} onClick={() => discover.mutate()}>
        <Search aria-hidden /> Discover tools
      </Button>
      <Button variant="outline" size="sm" disabled={busy} onClick={() => test.mutate()}>
        Test connection
      </Button>
      <Button variant="outline" size="sm" onClick={() => setEditing(true)}>
        Edit
      </Button>
      <ConfirmButton
        label="Remove"
        title={`Remove ${server.name}?`}
        description="Its tools, reviews and stored credential are deleted. Agents that use its tools run without them."
        onConfirm={() => remove.mutate()}
      />
      <label className="ml-1 flex items-center gap-2 text-sm">
        <Switch
          checked={server.enabled}
          disabled={toggle.isPending}
          onCheckedChange={(enabled) => toggle.mutate(enabled)}
        />
        Server enabled
      </label>
      {editing && <ServerForm server={server} onClose={() => setEditing(false)} />}
    </div>
  );
}

function Facts({ server }: { server: McpServer }) {
  const reported = [server.server_name, server.server_version].filter(Boolean).join(" ");
  const facts: [string, ReactNode][] = [
    ["Status", <ServerHealth key="health" server={server} />],
    [server.url ? "Address" : "Local server", server.url ?? server.stdio_id],
    ["Credential", server.has_credential ? `Stored, sent as ${server.auth_header}` : "None"],
    ["Reports itself as", reported || "Unknown"],
    ["Protocol", server.protocol_version ?? "Unknown"],
    ["Last discovery", server.last_discovered_at ? formatDate(server.last_discovered_at) : "Never"],
  ];
  return (
    <dl className="mb-8 grid gap-x-8 gap-y-4 rounded-lg border px-4 py-4 sm:grid-cols-2 lg:grid-cols-3">
      {facts.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-xs text-muted-foreground">{label}</dt>
          <dd className="mt-0.5 text-sm break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Tools({ server, canManage }: { server: McpServer; canManage: boolean }) {
  const tools = useServerTools(server);
  if (tools.error) return <ErrorState error={tools.error} onRetry={() => void tools.refetch()} />;
  if (!tools.data) return <ListSkeleton />;
  if (tools.data.items.length === 0)
    return (
      <EmptyState icon={Wrench} title={server.last_discovered_at ? "No tools" : "No tools yet"}>
        {server.checking
          ? "Asking the server for its tools."
          : server.last_discovered_at
            ? "The server offers no tools that can be used."
            : canManage
              ? "Discover the tools of this server to review them."
              : "An administrator has to discover the tools of this server first."}
      </EmptyState>
    );
  return (
    <>
      <ul className="divide-y overflow-hidden rounded-lg border">
        {tools.data.items.map((tool) => (
          <ToolRow key={tool.id} tool={tool} server={server} canManage={canManage} />
        ))}
      </ul>
      {tools.data.total > TOOL_LIMIT && (
        <p className="mt-2 text-sm text-muted-foreground">
          The first {TOOL_LIMIT} of {tools.data.total} tools are listed.
        </p>
      )}
    </>
  );
}

export default function McpServerPage() {
  const { id } = useParams<{ id: string }>();
  const { can } = useSession();
  const canManage = can("mcp:manage");
  const server = useMcpServer(id);
  if (server.error)
    return <ErrorState error={server.error} onRetry={() => void server.refetch()} />;
  if (!server.data) return <ListSkeleton />;
  const { name, health_message, skipped_tools, checking } = server.data;
  return (
    <>
      <Link href="/mcp" className="text-sm text-muted-foreground hover:text-foreground">
        MCP Registry
      </Link>
      <PageHeader title={name} />
      {canManage && <Actions server={server.data} />}
      {health_message && !checking && (
        <p role="alert" className="mb-6 rounded-md border border-destructive/40 px-4 py-3 text-sm break-words text-destructive">
          {health_message}
        </p>
      )}
      <Facts server={server.data} />
      <section aria-labelledby="tools">
        <h2 id="tools" className="font-medium">
          Tools
        </h2>
        <p className="mt-1 mb-3 text-sm text-muted-foreground">
          Names and descriptions come from the server. Read them before you enable a tool.
        </p>
        <Tools server={server.data} canManage={canManage} />
      </section>
      {skipped_tools.length > 0 && (
        <section aria-labelledby="skipped" className="mt-8">
          <h2 id="skipped" className="font-medium">
            Refused tools
          </h2>
          <ul className="mt-3 divide-y rounded-lg border text-sm">
            {skipped_tools.map((tool, index) => (
              <li key={index} className="px-4 py-3">
                <span className="font-mono text-[13px] break-words">{tool.name}</span>
                <span className="block text-muted-foreground">{tool.reason}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
