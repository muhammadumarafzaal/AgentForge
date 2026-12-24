"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Plus } from "lucide-react";
import { useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmButton } from "@/components/confirm-button";
import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { ErrorState, ListSkeleton } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
  api,
  errorMessage,
  type CreatedInvitation,
  type Invitation,
  type Member,
  type Role,
} from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useSession } from "@/lib/session";

const ROLES: Role[] = ["viewer", "evaluator", "developer", "admin", "owner"];
/** Roles the signed-in member may grant: up to their own. */
const grantable = (own: Role) =>
  ROLES.slice(0, ROLES.indexOf(own) + 1).map((role) => ({
    value: role,
    label: role[0].toUpperCase() + role.slice(1),
  }));

const inviteSchema = z.object({
  email: z.email("Enter a valid email address."),
  role: z.enum(["viewer", "evaluator", "developer", "admin", "owner"]),
});

function InviteMember({ onClose }: { onClose: () => void }) {
  const { organization } = useSession();
  const queryClient = useQueryClient();
  const form = useForm<z.infer<typeof inviteSchema>>({
    resolver: zodResolver(inviteSchema),
    defaultValues: { email: "", role: "developer" },
  });
  const invite = useMutation({
    mutationFn: (values: z.infer<typeof inviteSchema>) =>
      api.post<CreatedInvitation>("/organizations/current/invitations", values),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["invitations"] }),
  });
  const link = invite.data?.accept_url;
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={link ? "Share this link" : "Invite member"}
      description={
        link
          ? `${invite.data?.emailed ? `An email is on its way to ${invite.data.email}. You can also share this link yourself.` : `Email is not set up on this server. Give this link to ${invite.data?.email}.`} It works once, for 7 days, and is not shown again.`
          : undefined
      }
      submitLabel={link ? "Done" : "Create invitation"}
      pending={invite.isPending}
      error={invite.error}
      onSubmit={
        link
          ? (event) => {
              event.preventDefault();
              onClose();
            }
          : form.handleSubmit((values) => invite.mutate(values))
      }
    >
      {link ? (
        <div className="flex gap-2">
          <Input readOnly value={link} aria-label="Invitation link" className="font-mono text-xs" />
          <Button
            type="button"
            variant="outline"
            onClick={() =>
              navigator.clipboard.writeText(link).then(
                () => toast.success("Link copied"),
                () => toast.error("Could not copy. Select the link and copy it."),
              )
            }
          >
            <Copy aria-hidden /> Copy
          </Button>
        </div>
      ) : (
        <>
          <TextField form={form} name="email" label="Email" type="email" autoFocus />
          <Controller
            control={form.control}
            name="role"
            render={({ field }) => (
              <Field>
                <FieldLabel htmlFor="role">Role</FieldLabel>
                <Picker
                  id="role"
                  value={field.value}
                  onChange={field.onChange}
                  options={grantable(organization.role)}
                />
              </Field>
            )}
          />
        </>
      )}
    </FormDialog>
  );
}

export function MembersSettings() {
  const { user, organization, can } = useSession();
  const canManage = can("members:manage");
  const queryClient = useQueryClient();
  const [inviting, setInviting] = useState(false);
  const members = useQuery({
    queryKey: ["members"],
    queryFn: () => api.get<Member[]>("/organizations/current/members"),
  });
  const invitations = useQuery({
    queryKey: ["invitations"],
    queryFn: () => api.get<Invitation[]>("/organizations/current/invitations"),
    enabled: canManage,
  });
  const refresh = {
    onSuccess: () => {
      for (const key of ["members", "invitations", "session"])
        void queryClient.invalidateQueries({ queryKey: [key] });
    },
    onError: (error: unknown) => void toast.error(errorMessage(error)),
  };
  const changeRole = useMutation({
    mutationFn: ({ id, role }: { id: string; role: string }) =>
      api.patch(`/organizations/current/members/${id}`, { role }),
    ...refresh,
  });
  const remove = useMutation({
    mutationFn: (id: string) => api.delete(`/organizations/current/members/${id}`),
    ...refresh,
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api.delete(`/organizations/current/invitations/${id}`),
    ...refresh,
  });
  if (members.error)
    return <ErrorState error={members.error} onRetry={() => void members.refetch()} />;
  if (!members.data) return <ListSkeleton />;

  return (
    <div className="space-y-8">
      <section aria-labelledby="members">
        <div className="mb-3 flex items-center justify-between">
          <h2 id="members" className="font-medium">
            Members
          </h2>
          {canManage && (
            <Button onClick={() => setInviting(true)}>
              <Plus aria-hidden /> Invite member
            </Button>
          )}
        </div>
        <ul className="divide-y rounded-lg border">
          {members.data.map((member) => {
            const self = member.user_id === user.id;
            const editable =
              canManage && ROLES.indexOf(member.role) <= ROLES.indexOf(organization.role);
            return (
              <li key={member.user_id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1 basis-48">
                  <p className="font-medium">
                    {member.name}
                    {self && <span className="font-normal text-muted-foreground"> (you)</span>}
                  </p>
                  <p className="truncate text-sm text-muted-foreground">{member.email}</p>
                </div>
                {editable ? (
                  <Picker
                    aria-label={`Role of ${member.name}`}
                    className="w-32"
                    value={member.role}
                    onChange={(role) => changeRole.mutate({ id: member.user_id, role })}
                    options={grantable(organization.role)}
                  />
                ) : (
                  <span className="text-sm text-muted-foreground capitalize">{member.role}</span>
                )}
                {(editable || self) && (
                  <ConfirmButton
                    label={self ? "Leave" : "Remove"}
                    aria-label={self ? "Leave organization" : `Remove ${member.name}`}
                    title={self ? "Leave this organization?" : `Remove ${member.name}?`}
                    description={
                      self
                        ? "You lose access immediately. To return you need a new invitation."
                        : "They lose access immediately. The agents they created stay."
                    }
                    onConfirm={() => remove.mutate(member.user_id)}
                  />
                )}
              </li>
            );
          })}
        </ul>
      </section>
      {Boolean(invitations.data?.length) && (
        <section aria-labelledby="pending">
          <h2 id="pending" className="mb-3 font-medium">
            Pending invitations
          </h2>
          <ul className="divide-y rounded-lg border">
            {invitations.data?.map((invitation) => (
              <li key={invitation.id} className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
                <span className="flex-1">{invitation.email}</span>
                <span className="text-muted-foreground capitalize">{invitation.role}</span>
                <span className="text-muted-foreground">
                  Expires {formatDate(invitation.expires_at)}
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  aria-label={`Revoke invitation for ${invitation.email}`}
                  onClick={() => revoke.mutate(invitation.id)}
                >
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {inviting && <InviteMember onClose={() => setInviting(false)} />}
    </div>
  );
}
