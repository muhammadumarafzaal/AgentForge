"use client";

import { CircleAlert, Plus, Server } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { ServerHealth } from "@/components/mcp/labels";
import { ServerForm } from "@/components/mcp/server-form";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { Button } from "@/components/ui/button";
import { formatRelative } from "@/lib/format";
import { useMcpServers, type McpServer } from "@/lib/mcp";
import { useSession } from "@/lib/session";

function ServerRow({ server }: { server: McpServer }) {
  const facts = [
    server.url ?? `Local server: ${server.stdio_id}`,
    server.last_discovered_at
      ? `${server.enabled_tool_count} of ${server.tool_count} tools enabled`
      : "Tools not discovered yet",
    server.health_checked_at && `Checked ${formatRelative(server.health_checked_at)}`,
  ].filter(Boolean);
  return (
    <li className="relative flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 hover:bg-accent/40">
      <div className="min-w-0 flex-1 basis-64">
        <Link
          href={`/mcp/${server.id}`}
          className="font-medium outline-none after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-ring"
        >
          {server.name}
        </Link>
        <p className="text-sm break-words text-muted-foreground">{facts.join(" · ")}</p>
        {server.changed_tool_count > 0 && (
          <p className="flex items-center gap-1.5 text-sm text-warning">
            <CircleAlert className="size-4 shrink-0" aria-hidden />
            {server.changed_tool_count === 1
              ? "1 tool changed and needs a review"
              : `${server.changed_tool_count} tools changed and need a review`}
          </p>
        )}
      </div>
      <ServerHealth server={server} />
    </li>
  );
}

export default function McpRegistryPage() {
  const { can } = useSession();
  const servers = useMcpServers();
  const [registering, setRegistering] = useState(false);
  const register = can("mcp:manage") && (
    <Button onClick={() => setRegistering(true)}>
      <Plus aria-hidden /> Register server
    </Button>
  );
  return (
    <>
      <PageHeader
        title="MCP Registry"
        description="External servers whose tools agents may use."
        actions={servers.data?.length ? register : null}
      />
      {servers.error ? (
        <ErrorState error={servers.error} onRetry={() => void servers.refetch()} />
      ) : !servers.data ? (
        <ListSkeleton />
      ) : servers.data.length === 0 ? (
        <EmptyState icon={Server} title="No MCP servers" action={register}>
          {can("mcp:manage")
            ? "Register a server to discover its tools. Each tool stays disabled until you review it."
            : "Ask an administrator to register an MCP server."}
        </EmptyState>
      ) : (
        <ul className="divide-y rounded-lg border">
          {servers.data.map((server) => (
            <ServerRow key={server.id} server={server} />
          ))}
        </ul>
      )}
      {registering && <ServerForm onClose={() => setRegistering(false)} />}
    </>
  );
}
