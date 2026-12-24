"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { ErrorState, ListSkeleton } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api, errorMessage, type Member, type Workspace } from "@/lib/api";
import { useWorkspaces } from "@/lib/queries";
import { useSession } from "@/lib/session";

const schema = z.object({ name: z.string().trim().min(1, "Enter a name.").max(120) });

function CreateWorkspace({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const form = useForm({ resolver: zodResolver(schema), defaultValues: { name: "" } });
  const create = useMutation({
    mutationFn: (values: z.infer<typeof schema>) => api.post("/workspaces", values),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Create workspace"
      submitLabel="Create workspace"
      pending={create.isPending}
      error={create.error}
      onSubmit={form.handleSubmit((values) => create.mutate(values))}
    >
      <TextField form={form} name="name" label="Name" autoFocus />
    </FormDialog>
  );
}

function WorkspaceAccess({ workspace }: { workspace: Workspace }) {
  const queryClient = useQueryClient();
  const key = ["workspaces", workspace.id, "members"];
  const members = useQuery({
    queryKey: ["members"],
    queryFn: () => api.get<Member[]>("/organizations/current/members"),
  });
  const access = useQuery({
    queryKey: key,
    queryFn: () => api.get<string[]>(`/workspaces/${workspace.id}/members`),
  });
  const change = useMutation({
    mutationFn: ({ id, allowed }: { id: string; allowed: boolean }) =>
      allowed
        ? api.post(`/workspaces/${workspace.id}/members`, { user_id: id })
        : api.delete(`/workspaces/${workspace.id}/members/${id}`),
    onSettled: () => queryClient.invalidateQueries({ queryKey: key }),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const others = members.data?.filter((m) => m.role !== "owner" && m.role !== "admin") ?? [];
  return (
    <div className="basis-full border-t pt-3 text-sm">
      <p className="text-muted-foreground">
        Owners and admins always have access.{" "}
        {members.data && others.length === 0 && "There are no other members to add."}
      </p>
      <ul className="mt-2 space-y-2">
        {others.map((member) => {
          const id = `${workspace.id}-${member.user_id}`;
          return (
            <li key={member.user_id} className="flex items-center gap-2">
              <Checkbox
                id={id}
                disabled={!access.data || change.isPending}
                checked={access.data?.includes(member.user_id) ?? false}
                onCheckedChange={(allowed) =>
                  change.mutate({ id: member.user_id, allowed: allowed === true })
                }
              />
              <Label htmlFor={id}>{member.name}</Label>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function WorkspacesSettings() {
  const { can } = useSession();
  const canManage = can("workspaces:manage");
  const queryClient = useQueryClient();
  const [creating, setCreating] = useState(false);
  const workspaces = useWorkspaces();
  const restrict = useMutation({
    mutationFn: ({ id, restricted }: { id: string; restricted: boolean }) =>
      api.patch(`/workspaces/${id}`, { restricted }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["workspaces"] }),
    onError: (error) => toast.error(errorMessage(error)),
  });
  if (workspaces.error)
    return <ErrorState error={workspaces.error} onRetry={() => void workspaces.refetch()} />;
  if (!workspaces.data) return <ListSkeleton />;
  return (
    <>
      <div className="mb-3 flex items-center justify-between gap-4">
        <p className="text-sm text-muted-foreground">
          Everyone can open a workspace unless you restrict it.
        </p>
        {canManage && (
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> Create workspace
          </Button>
        )}
      </div>
      <ul className="divide-y rounded-lg border">
        {workspaces.data.map((workspace) => (
          <li key={workspace.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
            <span className="flex-1 font-medium">{workspace.name}</span>
            {canManage ? (
              <Label className="font-normal text-muted-foreground">
                Restricted
                <Switch
                  aria-label={`Restrict ${workspace.name}`}
                  checked={workspace.restricted}
                  onCheckedChange={(restricted) =>
                    restrict.mutate({ id: workspace.id, restricted })
                  }
                />
              </Label>
            ) : (
              workspace.restricted && (
                <span className="text-sm text-muted-foreground">Restricted</span>
              )
            )}
            {canManage && workspace.restricted && <WorkspaceAccess workspace={workspace} />}
          </li>
        ))}
      </ul>
      {creating && <CreateWorkspace onClose={() => setCreating(false)} />}
    </>
  );
}
