"use client";

import { useQuery } from "@tanstack/react-query";
import { Bot, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useDeferredValue, useState } from "react";

import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, type Agent, type Page } from "@/lib/api";
import { formatRelative } from "@/lib/format";
import { useProjects } from "@/lib/queries";
import { useSession } from "@/lib/session";

function Agents() {
  const { can } = useSession();
  const router = useRouter();
  const project = useSearchParams().get("project");
  const projects = useProjects();
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const q = useDeferredValue(search);
  const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (project) params.set("project_id", project);
  if (q) params.set("q", q);
  const agents = useQuery({
    queryKey: ["agents", "list", params.toString()],
    queryFn: () => api.get<Page<Agent>>(`/agents?${params}`),
    placeholderData: (previous) => previous,
  });
  const names = new Map(projects.data?.items.map((p) => [p.id, p.name]));
  const createLink = can("agents:write") && (
    <Link
      href={project ? `/agents/new?project=${project}` : "/agents/new"}
      className={buttonVariants()}
    >
      <Plus aria-hidden /> Create agent
    </Link>
  );
  const filtered = Boolean(project || q);

  return (
    <>
      <PageHeader title="Agents" actions={createLink} />
      <div className="mb-4 flex flex-wrap gap-2">
        <Input
          type="search"
          aria-label="Search agents"
          placeholder="Search agents"
          className="w-64"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
        />
        <Picker
          aria-label="Project"
          className="w-48"
          value={project ?? "all"}
          onChange={(value) => {
            setOffset(0);
            router.replace(value === "all" ? "/agents" : `/agents?project=${value}`);
          }}
          options={[
            { value: "all", label: "All projects" },
            ...(projects.data?.items ?? []).map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
      </div>
      {agents.error ? (
        <ErrorState error={agents.error} onRetry={() => void agents.refetch()} />
      ) : !agents.data ? (
        <ListSkeleton />
      ) : agents.data.items.length === 0 ? (
        <EmptyState
          icon={Bot}
          title={filtered ? "No matching agents" : "No agents yet"}
          action={!filtered && createLink}
        >
          {filtered
            ? "Try another search or project."
            : "An agent combines instructions, a model and the tools it may use."}
        </EmptyState>
      ) : (
        <>
          <ul className="divide-y rounded-lg border">
            {agents.data.items.map((agent) => (
              <li key={agent.id}>
                <Link
                  href={`/agents/${agent.id}`}
                  className="flex items-center gap-4 px-4 py-3 outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
                >
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">{agent.name}</span>
                    <span className="ml-2 font-mono text-xs text-muted-foreground">
                      v{agent.latest_version}
                    </span>
                    {agent.description && (
                      <span className="block truncate text-sm text-muted-foreground">
                        {agent.description}
                      </span>
                    )}
                  </span>
                  <span className="hidden text-sm text-muted-foreground sm:block">
                    {names.get(agent.project_id)}
                  </span>
                  <span className="text-sm whitespace-nowrap text-muted-foreground">
                    {formatRelative(agent.updated_at)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          <Pagination offset={offset} total={agents.data.total} onChange={setOffset} />
        </>
      )}
    </>
  );
}

export default function AgentsPage() {
  return (
    <Suspense fallback={<ListSkeleton />}>
      <Agents />
    </Suspense>
  );
}
