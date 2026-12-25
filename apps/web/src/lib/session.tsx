"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
  type ReactNode,
} from "react";

import { ErrorState } from "@/components/states";
import { Skeleton } from "@/components/ui/skeleton";
import {
  api,
  ApiError,
  organizationStore,
  type Membership,
  type Permission,
  type Session,
} from "@/lib/api";

type SessionContextValue = {
  user: Session["user"];
  memberships: Membership[];
  organization: Membership;
  /** Hides controls the server would reject. The server enforces every permission itself. */
  can: (permission: Permission) => boolean;
  switchOrganization: (id: string) => void;
  signOut: () => Promise<void>;
};

const SessionContext = createContext<SessionContextValue | null>(null);

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession must be used inside SessionProvider");
  return value;
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const selected = useSyncExternalStore(
    organizationStore.subscribe,
    organizationStore.get,
    () => null,
  );
  const session = useQuery({
    queryKey: ["session"],
    queryFn: async () => {
      const data = await api.get<Session>("/auth/me");
      const stored = organizationStore.get();
      const isMember = data.memberships.some((m) => m.organization_id === stored);
      if (!isMember && data.memberships[0])
        organizationStore.set(data.memberships[0].organization_id);
      return data;
    },
    staleTime: 60_000,
  });
  const signedOut = session.error instanceof ApiError && session.error.status === 401;

  useEffect(() => {
    if (!signedOut) return;
    const next = window.location.pathname + window.location.search;
    router.replace(next === "/" ? "/login" : `/login?next=${encodeURIComponent(next)}`);
  }, [signedOut, router]);

  const value = useMemo<SessionContextValue | null>(() => {
    const organization = session.data?.memberships.find((m) => m.organization_id === selected);
    if (!session.data || !organization) return null;
    return {
      user: session.data.user,
      memberships: session.data.memberships,
      organization,
      can: (permission) => organization.permissions.includes(permission),
      switchOrganization: (id) => {
        organizationStore.set(id);
        // Nothing cached for one organization may appear in another.
        queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== "session" });
        router.push("/");
      },
      signOut: async () => {
        await api.post("/auth/logout").catch(() => undefined);
        queryClient.clear();
        router.replace("/login");
      },
    };
  }, [session.data, selected, queryClient, router]);

  if (value) return <SessionContext value={value}>{children}</SessionContext>;
  if (session.data && session.data.memberships.length === 0)
    return (
      <ErrorState
        title="You are not in an organization"
        message="Ask an administrator for an invitation link."
      />
    );
  if (session.error && !signedOut)
    return <ErrorState error={session.error} onRetry={() => void session.refetch()} />;
  return (
    <div role="status" className="flex min-h-screen" aria-busy="true" aria-label="Loading">
      <div className="hidden w-60 border-r bg-sidebar md:block" />
      <div className="flex-1 space-y-4 p-8">
        <Skeleton className="h-7 w-48" />
        <Skeleton className="h-40 w-full" />
      </div>
    </div>
  );
}
