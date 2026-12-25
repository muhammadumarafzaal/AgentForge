"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { DevicesSettings } from "@/components/settings/devices";
import { DeleteSettings, ExportSettings } from "@/components/settings/organization-data";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { FieldError, FieldGroup } from "@/components/ui/field";
import { api, errorMessage } from "@/lib/api";
import { useSession } from "@/lib/session";

const nameSchema = z.object({ name: z.string().trim().min(1, "Enter a name.").max(120) });

function NameForm({
  label,
  value,
  path,
  disabled,
}: {
  label: string;
  value: string;
  path: string;
  disabled?: boolean;
}) {
  const queryClient = useQueryClient();
  const form = useForm({ resolver: zodResolver(nameSchema), values: { name: value } });
  const save = useMutation({
    mutationFn: (values: z.infer<typeof nameSchema>) => api.patch(path, values),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["session"] });
      toast.success("Saved");
    },
  });
  return (
    <form
      noValidate
      className="max-w-md"
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <FieldGroup>
        <TextField form={form} name="name" label={label} disabled={disabled} />
        {save.error && <FieldError>{errorMessage(save.error)}</FieldError>}
        {!disabled && (
          <Button
            type="submit"
            className="w-fit"
            disabled={save.isPending || !form.formState.isDirty}
          >
            Save
          </Button>
        )}
      </FieldGroup>
    </form>
  );
}

const passwordSchema = z.object({
  current_password: z.string().min(1, "Enter your current password."),
  new_password: z.string().min(10, "Use at least 10 characters.").max(128),
});

export function ProfileSettings() {
  const { user } = useSession();
  const form = useForm({
    resolver: zodResolver(passwordSchema),
    defaultValues: { current_password: "", new_password: "" },
  });
  const change = useMutation({
    mutationFn: (values: z.infer<typeof passwordSchema>) => api.post("/auth/password", values),
    onSuccess: () => {
      form.reset();
      toast.success("Password changed. Other devices were signed out.");
    },
  });
  return (
    <div className="space-y-10">
      <NameForm label="Your name" value={user.name} path="/auth/me" />
      <form
        noValidate
        className="max-w-md"
        onSubmit={form.handleSubmit((values) => change.mutate(values))}
      >
        <h2 className="mb-4 font-medium">Change password</h2>
        <FieldGroup>
          <TextField
            form={form}
            name="current_password"
            label="Current password"
            type="password"
            autoComplete="current-password"
          />
          <TextField
            form={form}
            name="new_password"
            label="New password"
            type="password"
            autoComplete="new-password"
            description="At least 10 characters."
          />
          {change.error && <FieldError>{errorMessage(change.error)}</FieldError>}
          <Button type="submit" className="w-fit" disabled={change.isPending}>
            Change password
          </Button>
        </FieldGroup>
      </form>
      <DevicesSettings />
    </div>
  );
}

export function OrganizationSettings() {
  const { organization, can } = useSession();
  const canManage = can("org:manage");
  return (
    <div className="space-y-10">
      <NameForm
        label="Organization name"
        value={organization.organization_name}
        path="/organizations/current"
        disabled={!canManage}
      />
      {canManage && (
        <>
          <ExportSettings />
          <DeleteSettings />
        </>
      )}
    </div>
  );
}
