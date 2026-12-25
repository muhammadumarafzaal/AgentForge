"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { Ban, CircleCheck, Clock, KeyRound, Plus } from "lucide-react";
import { useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmButton } from "@/components/confirm-button";
import { requestsPerMinute } from "@/components/deployments/deploy-form";
import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { SecretDialog } from "@/components/secret-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { StatusText } from "@/components/status-text";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { api, errorMessage } from "@/lib/api";
import {
  keyState,
  useApiKeys,
  useInvalidate,
  type ApiKey,
  type ApiKeyScope,
  type CreatedApiKey,
  type Deployment,
} from "@/lib/deployments";
import { formatDate, formatRelative } from "@/lib/format";

export const SCOPE_OPTIONS = [
  { value: "this", label: "This deployment" },
  { value: "all", label: "All deployments" },
];
const EXPIRY_OPTIONS = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "1 year" },
  { value: "never", label: "Never" },
];
const SCOPES: { value: ApiKeyScope; label: string; description: string }[] = [
  { value: "invoke", label: "Start runs", description: "Call the deployment." },
  { value: "runs:read", label: "Read runs", description: "Follow runs that this key started." },
];
const DAY = 86_400_000;

const schema = z.object({
  name: z.string().trim().min(1, "Enter a name.").max(120),
  target: z.string(),
  scopes: z.array(z.enum(["invoke", "runs:read"])).min(1, "Choose at least one."),
  expiry: z.string(),
  requests_per_minute: requestsPerMinute,
});
type Values = z.infer<typeof schema>;

function CreateKey({ deployment, onClose }: { deployment: Deployment; onClose: () => void }) {
  const invalidate = useInvalidate("api-keys");
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: {
      name: "",
      target: "this",
      scopes: ["invoke", "runs:read"],
      expiry: "90",
      requests_per_minute: 60,
    },
  });
  const create = useMutation({
    mutationFn: ({ name, target, scopes, expiry, requests_per_minute }: Values) =>
      api.post<CreatedApiKey>("/api-keys", {
        name,
        scopes,
        requests_per_minute,
        deployment_id: target === "this" ? deployment.id : null,
        expires_at:
          expiry === "never" ? null : new Date(Date.now() + Number(expiry) * DAY).toISOString(),
      }),
    onSuccess: () => invalidate(),
  });
  if (create.data)
    return (
      <SecretDialog
        title="Copy your API key"
        label="API key"
        secret={create.data.key}
        onClose={onClose}
      >
        This is the only time the key is shown. Store it like a password.
      </SecretDialog>
    );
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Create API key"
      submitLabel="Create key"
      pending={create.isPending}
      error={create.error}
      onSubmit={form.handleSubmit((values) => create.mutate(values))}
    >
      <TextField
        form={form}
        name="name"
        label="Name"
        placeholder="Website backend"
        description="Names the program that uses the key. Give each program its own."
        autoFocus
      />
      <Controller
        control={form.control}
        name="scopes"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <fieldset className="space-y-2">
              <legend className="mb-2 text-sm font-medium">Allowed to</legend>
              {SCOPES.map((scope) => (
                <div key={scope.value} className="flex items-start gap-2">
                  <Checkbox
                    id={`scope-${scope.value}`}
                    checked={field.value.includes(scope.value)}
                    onCheckedChange={(checked) =>
                      field.onChange(
                        checked
                          ? [...field.value, scope.value]
                          : field.value.filter((value) => value !== scope.value),
                      )
                    }
                  />
                  <div className="text-sm">
                    <FieldLabel htmlFor={`scope-${scope.value}`}>{scope.label}</FieldLabel>
                    <FieldDescription>{scope.description}</FieldDescription>
                  </div>
                </div>
              ))}
            </fieldset>
            {fieldState.error && <FieldError>{fieldState.error.message}</FieldError>}
          </Field>
        )}
      />
      <div className="grid gap-4 sm:grid-cols-2">
        <Controller
          control={form.control}
          name="target"
          render={({ field }) => (
            <Field>
              <FieldLabel htmlFor="key-target">Works for</FieldLabel>
              <Picker
                id="key-target"
                value={field.value}
                onChange={field.onChange}
                options={SCOPE_OPTIONS}
              />
            </Field>
          )}
        />
        <Controller
          control={form.control}
          name="expiry"
          render={({ field }) => (
            <Field>
              <FieldLabel htmlFor="key-expiry">Expires after</FieldLabel>
              <Picker
                id="key-expiry"
                value={field.value}
                onChange={field.onChange}
                options={EXPIRY_OPTIONS}
              />
            </Field>
          )}
        />
      </div>
      <TextField form={form} name="requests_per_minute" label="Calls per minute" numeric />
    </FormDialog>
  );
}

function KeyStatus({ apiKey }: { apiKey: ApiKey }) {
  const state = keyState(apiKey);
  if (state === "revoked") return <StatusText icon={Ban} tone="muted">Revoked</StatusText>;
  if (state === "expired") return <StatusText icon={Clock} tone="warning">Expired</StatusText>;
  return <StatusText icon={CircleCheck} tone="success">Active</StatusText>;
}

export function ApiKeys({ deployment }: { deployment: Deployment }) {
  const invalidate = useInvalidate("api-keys");
  const keys = useApiKeys(deployment.id);
  const [creating, setCreating] = useState(false);
  const revoke = useMutation({
    mutationFn: (id: string) => api.delete(`/api-keys/${id}`),
    onSuccess: () => invalidate(),
    onError: (error) => void toast.error(errorMessage(error)),
  });
  const create = (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden /> Create API key
    </Button>
  );
  return (
    <>
      {keys.error ? (
        <ErrorState error={keys.error} onRetry={() => void keys.refetch()} />
      ) : !keys.data ? (
        <ListSkeleton />
      ) : keys.data.items.length === 0 ? (
        <EmptyState icon={KeyRound} title="No API keys" action={create}>
          A program needs a key to call this deployment. A key cannot sign in or change anything
          else.
        </EmptyState>
      ) : (
        <>
          <div className="mb-3 flex justify-end">{create}</div>
          <ul className="divide-y rounded-lg border">
            {keys.data.items.map((key) => {
              const facts = [
                key.deployment_id ? "This deployment" : "All deployments",
                key.scopes
                  .map((scope) => SCOPES.find((s) => s.value === scope)?.label.toLowerCase())
                  .join(", "),
                `${key.requests_per_minute} calls per minute`,
                key.last_used_at ? `last used ${formatRelative(key.last_used_at)}` : "never used",
                key.expires_at && !key.revoked_at && `expires ${formatDate(key.expires_at)}`,
              ].filter(Boolean);
              return (
                <li key={key.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
                  <div className="min-w-0 flex-1 basis-64">
                    <p className="font-medium break-words">
                      {key.name}
                      <span className="ml-2 font-mono text-xs font-normal text-muted-foreground">
                        {key.prefix}…
                      </span>
                    </p>
                    <p className="text-sm text-muted-foreground">{facts.join(" · ")}</p>
                  </div>
                  <KeyStatus apiKey={key} />
                  {!key.revoked_at && (
                    <ConfirmButton
                      label="Revoke"
                      aria-label={`Revoke ${key.name}`}
                      title={`Revoke ${key.name}?`}
                      description="Programs that use this key are refused from now on. This cannot be undone."
                      onConfirm={() => revoke.mutate(key.id)}
                    />
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
      {creating && <CreateKey deployment={deployment} onClose={() => setCreating(false)} />}
    </>
  );
}
