"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useSyncExternalStore } from "react";

import { Button, buttonVariants } from "@/components/ui/button";
import { FieldError } from "@/components/ui/field";
import { api, errorMessage, organizationStore, type Session } from "@/lib/api";
import { cn } from "cn";

const TOKEN_KEY = "agentforge.invitation";

/** The token sits in the URL fragment, which browsers never send to a server. */
function readToken(): string | null {
  const token = window.location.hash.slice(1);
  if (token) window.sessionStorage.setItem(TOKEN_KEY, token);
  return token || window.sessionStorage.getItem(TOKEN_KEY);
}

export default function InvitePage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const token = useSyncExternalStore(() => () => undefined, readToken, () => null);
  const session = useQuery({
    queryKey: ["session"],
    queryFn: () => api.get<Session>("/auth/me"),
    retry: false,
  });
  const accept = useMutation({
    mutationFn: () => api.post<{ id: string }>("/organizations/invitations/accept", { token }),
    onSuccess: (organization) => {
      window.sessionStorage.removeItem(TOKEN_KEY);
      organizationStore.set(organization.id);
      queryClient.clear();
      router.replace("/");
    },
  });

  return (
    <>
      <h1 className="text-xl font-semibold tracking-tight">Join an organization</h1>
      {session.isPending ? null : session.data ? (
        <div className="mt-4 space-y-4">
          <p className="text-sm text-muted-foreground">
            You are signed in as {session.data.user.email}. The invitation must have been sent to
            this address.
          </p>
          {accept.error && <FieldError>{errorMessage(accept.error)}</FieldError>}
          <Button
            size="lg"
            className="w-full"
            disabled={!token || accept.isPending}
            onClick={() => accept.mutate()}
          >
            Accept invitation
          </Button>
          {!token && <FieldError>This link has no invitation. Ask for a new one.</FieldError>}
        </div>
      ) : (
        <div className="mt-4 space-y-3">
          <p className="text-sm text-muted-foreground">
            Use the email address that was invited.
          </p>
          <Link href="/register?next=/invite" className={buttonVariants({ size: "lg", className: "w-full" })}>
            Create an account
          </Link>
          <Link
            href="/login?next=/invite"
            className={cn(buttonVariants({ variant: "outline", size: "lg" }), "w-full")}
          >
            Sign in
          </Link>
        </div>
      )}
    </>
  );
}
