"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { api, errorMessage, type Member, type Role } from "@/lib/api";
import { useMembers, type KnowledgeDocument } from "@/lib/knowledge";
import { useSession } from "@/lib/session";

/** Owners can always read, so choosing them would change nothing. */
const ROLES: { value: Role; label: string }[] = [
  { value: "admin", label: "Admins" },
  { value: "developer", label: "Developers" },
  { value: "evaluator", label: "Evaluators" },
  { value: "viewer", label: "Viewers" },
];

export function describeAccess(document: KnowledgeDocument, members: Member[]): string {
  if (document.visibility !== "restricted") return "Everyone in the project";
  const people = document.allowed_user_ids.map(
    (id) => members.find((m) => m.user_id === id)?.name ?? "A former member",
  );
  const roles = ROLES.filter((r) => document.allowed_roles.includes(r.value)).map((r) => r.label);
  return [...roles, ...people, "Owners"].join(", ");
}

function Choice({
  id,
  label,
  checked,
  onChange,
}: {
  id: string;
  label: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <Field orientation="horizontal">
      <Checkbox id={id} checked={checked} onCheckedChange={onChange} />
      <FieldLabel htmlFor={id} className="min-w-0 flex-1 font-normal">
        <span className="min-w-0 break-words">{label}</span>
      </FieldLabel>
    </Field>
  );
}

const toggle = <T,>(items: T[], item: T, on: boolean) =>
  on ? [...items, item] : items.filter((other) => other !== item);

export function DocumentAccess({
  document,
  onClose,
  onSaved,
}: {
  document: KnowledgeDocument;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const { user, organization } = useSession();
  const members = useMembers();
  const [visibility, setVisibility] = useState<string>(document.visibility);
  const [roles, setRoles] = useState<Role[]>(document.allowed_roles);
  const [chosen, setPeople] = useState<string[]>(document.allowed_user_ids);
  // The server rejects people who left the organization.
  const people = chosen.filter((id) => members.data?.some((m) => m.user_id === id));
  const restricted = visibility === "restricted";
  const nobody = restricted && roles.length === 0 && people.length === 0;
  const losesAccess =
    restricted &&
    organization.role !== "owner" &&
    !roles.includes(organization.role) &&
    !people.includes(user.id);
  const save = useMutation({
    mutationFn: () =>
      api.patch(`/documents/${document.id}`, {
        access: {
          visibility,
          allowed_roles: restricted ? roles : [],
          allowed_user_ids: restricted ? people : [],
        },
      }),
    onSuccess: async () => {
      await onSaved();
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Who can read this document"
      description="Agents use the document only for people who can read it."
      submitLabel="Save"
      pending={save.isPending || members.isPending || nobody}
      error={save.error}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <Field>
        <FieldLabel htmlFor="visibility">Access</FieldLabel>
        <Picker
          id="visibility"
          value={visibility}
          onChange={setVisibility}
          options={[
            { value: "project", label: "Everyone in the project" },
            { value: "restricted", label: "Chosen roles and people" },
          ]}
        />
      </Field>
      {restricted && (
        <>
          <fieldset className="space-y-2.5">
            <legend className="mb-2 text-sm font-medium">Roles</legend>
            {ROLES.map((role) => (
              <Choice
                key={role.value}
                id={`role-${role.value}`}
                label={role.label}
                checked={roles.includes(role.value)}
                onChange={(on) => setRoles(toggle(roles, role.value, on))}
              />
            ))}
          </fieldset>
          <fieldset className="max-h-48 min-w-0 space-y-2.5 overflow-y-auto">
            <legend className="mb-2 text-sm font-medium">People</legend>
            {members.error && <FieldError>{errorMessage(members.error)}</FieldError>}
            {members.data?.map((member) => (
              <Choice
                key={member.user_id}
                id={`person-${member.user_id}`}
                label={`${member.name} (${member.email})`}
                checked={people.includes(member.user_id)}
                onChange={(on) => setPeople(toggle(people, member.user_id, on))}
              />
            ))}
          </fieldset>
          <FieldDescription>
            {nobody
              ? "Choose at least one role or person."
              : losesAccess
                ? "You are not among them, so you will lose access when you save."
                : "Organization owners can always read it."}
          </FieldDescription>
        </>
      )}
    </FormDialog>
  );
}
