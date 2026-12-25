"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import {
  Ban,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  CircleX,
  Plus,
  Webhook as Icon,
} from "lucide-react";
import { useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmButton } from "@/components/confirm-button";
import { SCOPE_OPTIONS } from "@/components/deployments/api-keys";
import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { SecretDialog } from "@/components/secret-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/states";
import { StatusText } from "@/components/status-text";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Switch } from "@/components/ui/switch";
import { api, errorMessage } from "@/lib/api";
import {
  useDeliveries,
  useInvalidate,
  useWebhooks,
  type Delivery,
  type Deployment,
  type Webhook,
  type WebhookEvent,
  type WebhookWithSecret,
} from "@/lib/deployments";
import { formatDate, formatRelative } from "@/lib/format";

const EVENTS: { value: WebhookEvent; label: string }[] = [
  { value: "run.succeeded", label: "A run succeeded" },
  { value: "run.failed", label: "A run failed" },
  { value: "approval.requested", label: "A run asks for an approval" },
];
const SHOWN_DELIVERIES = 20;

const schema = z.object({
  url: z.string().trim().min(1, "Enter an address.").max(500),
  events: z
    .array(z.enum(["run.succeeded", "run.failed", "approval.requested"]))
    .min(1, "Choose at least one."),
  target: z.string(),
});
type Values = z.infer<typeof schema>;

function SigningSecret({ secret, onClose }: { secret: string; onClose: () => void }) {
  return (
    <SecretDialog
      title="Copy the signing secret"
      label="Signing secret"
      secret={secret}
      onClose={onClose}
    >
      This is the only time it is shown. Use it to check the webhook-signature header, as described
      on{" "}
      <a
        href="https://www.standardwebhooks.com"
        target="_blank"
        rel="noreferrer"
        className="underline"
      >
        standardwebhooks.com
      </a>
      .
    </SecretDialog>
  );
}

/** Adds a webhook, or edits the one that is given. */
function WebhookForm({
  deployment,
  webhook,
  onClose,
}: {
  deployment: Deployment;
  webhook?: Webhook;
  onClose: () => void;
}) {
  const invalidate = useInvalidate("webhooks");
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: {
      url: webhook?.url ?? "",
      events: webhook?.events ?? ["run.succeeded", "run.failed"],
      target: "this",
    },
  });
  const save = useMutation({
    mutationFn: async ({ url, events, target }: Values) => {
      if (webhook) {
        await api.patch(`/webhooks/${webhook.id}`, { url, events });
        return null;
      }
      const deployment_id = target === "this" ? deployment.id : null;
      return api.post<WebhookWithSecret>("/webhooks", { url, events, deployment_id });
    },
    onSuccess: async (created) => {
      await invalidate();
      if (!created) onClose();
    },
  });
  if (save.data) return <SigningSecret secret={save.data.secret} onClose={onClose} />;
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={webhook ? "Edit webhook" : "Add webhook"}
      description="AgentForge sends a signed POST request with the id and status of the run. It never contains the input or the output."
      submitLabel={webhook ? "Save" : "Add webhook"}
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <TextField
        form={form}
        name="url"
        label="Address"
        type="url"
        placeholder="https://example.com/webhooks/agentforge"
        description="Must use https and be reachable from the internet. Redirects are not followed."
        autoFocus
      />
      <Controller
        control={form.control}
        name="events"
        render={({ field, fieldState }) => (
          <Field data-invalid={fieldState.invalid}>
            <fieldset className="space-y-2">
              <legend className="mb-2 text-sm font-medium">Send when</legend>
              {EVENTS.map((event) => (
                <div key={event.value} className="flex items-center gap-2">
                  <Checkbox
                    id={`event-${event.value}`}
                    checked={field.value.includes(event.value)}
                    onCheckedChange={(checked) =>
                      field.onChange(
                        checked
                          ? [...field.value, event.value]
                          : field.value.filter((value) => value !== event.value),
                      )
                    }
                  />
                  <FieldLabel htmlFor={`event-${event.value}`} className="font-normal">
                    {event.label}
                  </FieldLabel>
                </div>
              ))}
            </fieldset>
            {fieldState.error && <FieldError>{fieldState.error.message}</FieldError>}
          </Field>
        )}
      />
      {!webhook && (
        <Controller
          control={form.control}
          name="target"
          render={({ field }) => (
            <Field>
              <FieldLabel htmlFor="webhook-target">Runs of</FieldLabel>
              <Picker
                id="webhook-target"
                value={field.value}
                onChange={field.onChange}
                options={[SCOPE_OPTIONS[0], { value: "all", label: "The whole organization" }]}
              />
              <FieldDescription>
                The whole organization includes runs that people start in the app.
              </FieldDescription>
            </Field>
          )}
        />
      )}
    </FormDialog>
  );
}

const DELIVERY_STATUS = {
  pending: { icon: CircleDashed, tone: "muted", label: "Waiting" },
  succeeded: { icon: CircleCheck, tone: "success", label: "Delivered" },
  failed: { icon: CircleX, tone: "danger", label: "Failed" },
} as const;

function DeliveryRow({ delivery, onRedeliver }: { delivery: Delivery; onRedeliver?: () => void }) {
  const { icon, tone, label } = DELIVERY_STATUS[delivery.status];
  const facts = [
    formatDate(delivery.created_at),
    delivery.attempts === 1 ? "1 attempt" : `${delivery.attempts} attempts`,
    delivery.response_status && `status ${delivery.response_status}`,
    delivery.next_attempt_at &&
      delivery.attempts > 0 &&
      `next attempt ${formatRelative(delivery.next_attempt_at)}`,
  ].filter(Boolean);
  return (
    <li className="px-4 py-3">
      <details>
        <summary className="flex cursor-pointer flex-wrap items-center gap-x-4 gap-y-1">
          <span className="min-w-0 flex-1 basis-56">
            <span className="font-mono text-[13px]">{delivery.event_type}</span>
            <span className="block text-xs text-muted-foreground">{facts.join(" · ")}</span>
          </span>
          <StatusText icon={icon} tone={tone}>
            {label}
          </StatusText>
        </summary>
        <div className="mt-3 space-y-3 text-sm">
          {delivery.error_message && (
            <p className="break-words text-destructive">{delivery.error_message}</p>
          )}
          <div>
            <p className="mb-1 text-xs text-muted-foreground">Sent</p>
            <pre className="max-h-64 overflow-auto rounded-md border bg-card p-3 font-mono text-xs break-words whitespace-pre-wrap">
              {JSON.stringify(delivery.payload, null, 2)}
            </pre>
          </div>
          {delivery.response_excerpt && (
            <div>
              <p className="mb-1 text-xs text-muted-foreground">Start of the response</p>
              <pre className="max-h-40 overflow-auto rounded-md border bg-card p-3 font-mono text-xs break-words whitespace-pre-wrap">
                {delivery.response_excerpt}
              </pre>
            </div>
          )}
          {onRedeliver && (
            <Button variant="outline" size="sm" onClick={onRedeliver}>
              Send again
            </Button>
          )}
        </div>
      </details>
    </li>
  );
}

function Deliveries({ webhook }: { webhook: Webhook }) {
  const invalidate = useInvalidate("webhooks");
  const deliveries = useDeliveries(webhook.id, SHOWN_DELIVERIES);
  const redeliver = useMutation({
    mutationFn: (id: string) => api.post(`/webhooks/${webhook.id}/deliveries/${id}/redeliver`),
    onSuccess: () => invalidate(),
    onError: (error) => void toast.error(errorMessage(error)),
  });
  if (deliveries.error)
    return <ErrorState error={deliveries.error} onRetry={() => void deliveries.refetch()} />;
  if (!deliveries.data) return <ListSkeleton rows={2} />;
  if (deliveries.data.items.length === 0)
    return <p className="text-sm text-muted-foreground">Nothing has been sent yet.</p>;
  return (
    <>
      <ul className="divide-y rounded-lg border">
        {deliveries.data.items.map((delivery) => (
          <DeliveryRow
            key={delivery.id}
            delivery={delivery}
            onRedeliver={
              webhook.enabled && delivery.status !== "pending"
                ? () => redeliver.mutate(delivery.id)
                : undefined
            }
          />
        ))}
      </ul>
      {deliveries.data.total > SHOWN_DELIVERIES && (
        <p className="mt-2 text-sm text-muted-foreground">
          The latest {SHOWN_DELIVERIES} of {deliveries.data.total} deliveries are listed.
        </p>
      )}
    </>
  );
}

function WebhookStatus({ webhook }: { webhook: Webhook }) {
  if (webhook.auto_disabled_at)
    return <StatusText icon={CircleX} tone="danger">Disabled after failures</StatusText>;
  if (!webhook.enabled) return <StatusText icon={Ban} tone="muted">Disabled</StatusText>;
  if (webhook.consecutive_failures > 0)
    return <StatusText icon={CircleAlert} tone="warning">Failing</StatusText>;
  return null;
}

function WebhookCard({ webhook, deployment }: { webhook: Webhook; deployment: Deployment }) {
  const invalidate = useInvalidate("webhooks");
  const [editing, setEditing] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const url = `/webhooks/${webhook.id}`;
  const onError = (error: unknown) => void toast.error(errorMessage(error));
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.patch(url, { enabled }),
    onSuccess: () => invalidate(),
    onError,
  });
  const test = useMutation({
    mutationFn: () => api.post(`${url}/test`),
    onSuccess: () => invalidate(),
    onError,
  });
  const rotate = useMutation({
    mutationFn: () => api.post<WebhookWithSecret>(`${url}/rotate-secret`),
    onSuccess: (rotated) => {
      setSecret(rotated.secret);
      return invalidate();
    },
    onError,
  });
  const remove = useMutation({
    mutationFn: () => api.delete(url),
    onSuccess: () => invalidate(),
    onError,
  });
  return (
    <li className="space-y-4 rounded-lg border p-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-64">
          <h3 className="font-mono text-[13px] break-all">{webhook.url}</h3>
          <p className="text-sm text-muted-foreground">
            {webhook.events.join(", ")} ·{" "}
            {webhook.deployment_id ? "This deployment" : "The whole organization"}
          </p>
        </div>
        <WebhookStatus webhook={webhook} />
      </div>
      {webhook.auto_disabled_at && (
        <p role="alert" className="text-sm text-destructive">
          Too many attempts failed in a row. Repair the receiver, then enable the webhook again.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={!webhook.enabled || test.isPending}
          onClick={() => test.mutate()}
        >
          Send test event
        </Button>
        <Button variant="outline" size="sm" onClick={() => setEditing(true)}>
          Edit
        </Button>
        <ConfirmButton
          label="Replace secret"
          title="Replace the signing secret?"
          description="You get a new secret. For 24 hours each request is signed with both, so the receiver can switch without missing anything."
          onConfirm={() => rotate.mutate()}
        />
        <ConfirmButton
          label="Delete"
          title="Delete this webhook?"
          description="Its delivery log is deleted too."
          onConfirm={() => remove.mutate()}
        />
        <label className="ml-1 flex items-center gap-2 text-sm">
          <Switch
            checked={webhook.enabled}
            disabled={toggle.isPending}
            onCheckedChange={(enabled) => toggle.mutate(enabled)}
          />
          Enabled
        </label>
      </div>
      <section aria-label={`Deliveries to ${webhook.url}`}>
        <h4 className="mb-2 text-sm font-medium">Deliveries</h4>
        <Deliveries webhook={webhook} />
      </section>
      {editing && (
        <WebhookForm deployment={deployment} webhook={webhook} onClose={() => setEditing(false)} />
      )}
      {secret && <SigningSecret secret={secret} onClose={() => setSecret(null)} />}
    </li>
  );
}

export function Webhooks({ deployment }: { deployment: Deployment }) {
  const webhooks = useWebhooks(deployment.id);
  const [adding, setAdding] = useState(false);
  const add = (
    <Button onClick={() => setAdding(true)}>
      <Plus aria-hidden /> Add webhook
    </Button>
  );
  return (
    <>
      {webhooks.error ? (
        <ErrorState error={webhooks.error} onRetry={() => void webhooks.refetch()} />
      ) : !webhooks.data ? (
        <ListSkeleton />
      ) : webhooks.data.length === 0 ? (
        <EmptyState icon={Icon} title="No webhooks" action={add}>
          A webhook tells your server when a run has ended, so it does not have to ask.
        </EmptyState>
      ) : (
        <>
          <div className="mb-3 flex justify-end">{add}</div>
          <ul className="space-y-4">
            {webhooks.data.map((webhook) => (
              <WebhookCard key={webhook.id} webhook={webhook} deployment={deployment} />
            ))}
          </ul>
        </>
      )}
      {adding && <WebhookForm deployment={deployment} onClose={() => setAdding(false)} />}
    </>
  );
}
