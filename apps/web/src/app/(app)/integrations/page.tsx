"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleDashed, CircleX, Plug, Plus } from "lucide-react";
import { useState } from "react";
import { Controller, useForm, useWatch } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { ConfirmButton } from "@/components/confirm-button";
import { FormDialog } from "@/components/form-dialog";
import { PAGE_SIZE, Pagination } from "@/components/pagination";
import { Picker } from "@/components/picker";
import { MockBadge } from "@/components/run-status";
import { EmptyState, ErrorState, ListSkeleton, PageHeader } from "@/components/states";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  api,
  errorMessage,
  type CatalogModel,
  type Provider,
  type ProviderKind,
} from "@/lib/api";
import { formatNumber, formatRelative } from "@/lib/format";
import { useModels, useProviderKinds, useProviders } from "@/lib/queries";
import { useSession } from "@/lib/session";

const KINDS: Record<ProviderKind, string> = {
  mock: "Mock (no model is called)",
  openai: "OpenAI",
  anthropic: "Anthropic",
  gemini: "Google Gemini",
  openrouter: "OpenRouter",
  groq: "Groq",
  ollama: "Ollama",
};

const KEY_PAGES: Partial<Record<ProviderKind, string>> = {
  openai: "https://platform.openai.com/api-keys",
  anthropic: "https://platform.claude.com/settings/keys",
  gemini: "https://aistudio.google.com/apikey",
  openrouter: "https://openrouter.ai/settings/keys",
  groq: "https://console.groq.com/keys",
};

function useInvalidate() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all(
      ["providers", "models"].map((key) => queryClient.invalidateQueries({ queryKey: [key] })),
    );
}

const connectSchema = z.object({
  kind: z.enum(["mock", "openai", "anthropic", "gemini", "openrouter", "groq", "ollama"]),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  api_key: z.string(),
  base_url: z.string(),
});

function ConnectProvider({ onClose }: { onClose: () => void }) {
  const invalidate = useInvalidate();
  const kinds = useProviderKinds();
  const form = useForm<z.infer<typeof connectSchema>>({
    resolver: zodResolver(connectSchema),
    defaultValues: {
      kind: "mock",
      name: "Mock",
      api_key: "",
      base_url: "http://127.0.0.1:11434",
    },
  });
  const kind = useWatch({ control: form.control, name: "kind" });
  const info = kinds.data?.find((k) => k.kind === kind);
  const connect = useMutation({
    mutationFn: async (values: z.infer<typeof connectSchema>) => {
      const provider = await api.post<Provider>("/providers", {
        name: values.name,
        kind: values.kind,
        api_key: info?.requires_key ? values.api_key : undefined,
        base_url: info?.custom_base_url ? values.base_url : undefined,
      });
      return values.kind === "mock"
        ? provider
        : api.post<Provider>(`/providers/${provider.id}/check`);
    },
    onSuccess: async (provider) => {
      await invalidate();
      onClose();
      if (provider.health === "unhealthy")
        toast.error(`${provider.name} was saved but could not connect.`, {
          description: provider.health_message,
        });
      else toast.success(`${provider.name} connected`);
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Connect provider"
      submitLabel="Connect"
      pending={connect.isPending || kinds.isPending}
      error={connect.error ?? kinds.error}
      onSubmit={form.handleSubmit((values) => {
        if (info?.requires_key && values.api_key.length < 8)
          return form.setError("api_key", { message: "Enter the API key." });
        connect.mutate(values);
      })}
    >
      <Controller
        control={form.control}
        name="kind"
        render={({ field }) => (
          <Field>
            <FieldLabel htmlFor="kind">Provider</FieldLabel>
            <Picker
              id="kind"
              value={field.value}
              onChange={(value) => {
                field.onChange(value);
                form.setValue(
                  "name",
                  value === "mock" ? "Mock" : KINDS[value as ProviderKind],
                );
              }}
              options={Object.entries(KINDS).map(([value, label]) => ({ value, label }))}
            />
          </Field>
        )}
      />
      <TextField form={form} name="name" label="Name" />
      {info?.requires_key && (
        <TextField
          form={form}
          name="api_key"
          label="API key"
          type="password"
          autoComplete="off"
          description={
            <>
              <a href={KEY_PAGES[kind]} target="_blank" rel="noreferrer">
                Create a key at {KINDS[kind]}
              </a>
              . It is stored encrypted and cannot be viewed again after saving.
            </>
          }
        />
      )}
      {info?.custom_base_url && (
        <TextField
          form={form}
          name="base_url"
          label="Server address"
          description="Must be listed in the server's OLLAMA_ALLOWED_HOSTS setting."
        />
      )}
    </FormDialog>
  );
}

const keySchema = z.object({ api_key: z.string().min(8, "Enter the API key.") });

function ReplaceKey({ provider, onClose }: { provider: Provider; onClose: () => void }) {
  const invalidate = useInvalidate();
  const form = useForm({ resolver: zodResolver(keySchema), defaultValues: { api_key: "" } });
  const replace = useMutation({
    mutationFn: (values: z.infer<typeof keySchema>) =>
      api.patch(`/providers/${provider.id}`, values),
    onSuccess: async () => {
      await invalidate();
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Replace the key for ${provider.name}`}
      submitLabel="Replace key"
      pending={replace.isPending}
      error={replace.error}
      onSubmit={form.handleSubmit((values) => replace.mutate(values))}
    >
      <TextField form={form} name="api_key" label="New API key" type="password" autoComplete="off" />
    </FormDialog>
  );
}

const price = z.number().min(0, "Enter 0 or more.").nullable();
const priceSchema = z.object({
  input_price: price,
  output_price: price,
  cached_input_price: price,
});

function EditPrice({ model, onClose }: { model: CatalogModel; onClose: () => void }) {
  const invalidate = useInvalidate();
  const number = (value: string | null) => (value === null ? null : Number(value));
  const form = useForm({
    resolver: zodResolver(priceSchema),
    defaultValues: {
      input_price: number(model.input_price),
      output_price: number(model.output_price),
      cached_input_price: number(model.cached_input_price),
    },
  });
  const save = useMutation({
    mutationFn: (values: z.infer<typeof priceSchema>) => api.patch(`/models/${model.id}`, values),
    onSuccess: async () => {
      await invalidate();
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Price of ${model.display_name}`}
      description="US dollars per million tokens. New runs use these rates to estimate cost."
      submitLabel="Save price"
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <TextField form={form} name="input_price" label="Input" numeric />
      <TextField form={form} name="output_price" label="Output" numeric />
      <TextField
        form={form}
        name="cached_input_price"
        label="Cached input (optional)"
        numeric
        description="Uses the input price when empty."
      />
    </FormDialog>
  );
}

function Health({ provider }: { provider: Provider }) {
  const [Icon, label, tone] =
    provider.health === "healthy"
      ? [CircleCheck, "Connected", "text-success"]
      : provider.health === "unhealthy"
        ? [CircleX, "Connection failed", "text-destructive"]
        : [CircleDashed, "Not checked", "text-muted-foreground"];
  return (
    <span className={`inline-flex items-center gap-1.5 text-sm ${tone}`}>
      <Icon className="size-4" aria-hidden /> {label}
    </span>
  );
}

function ProviderRow({ provider, canManage }: { provider: Provider; canManage: boolean }) {
  const invalidate = useInvalidate();
  const [replacing, setReplacing] = useState(false);
  const options = {
    onSuccess: () => void invalidate(),
    onError: (error: unknown) => void toast.error(errorMessage(error)),
  };
  const check = useMutation({
    mutationFn: () => api.post(`/providers/${provider.id}/check`),
    ...options,
  });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.patch(`/providers/${provider.id}`, { enabled }),
    ...options,
  });
  const remove = useMutation({
    mutationFn: () => api.delete(`/providers/${provider.id}`),
    ...options,
  });
  const facts = [
    KINDS[provider.kind],
    provider.key_last_four && `Key ending ${provider.key_last_four}`,
    provider.base_url,
    `${formatNumber(provider.model_count)} ${provider.model_count === 1 ? "model" : "models"}`,
    provider.health_checked_at && `Checked ${formatRelative(provider.health_checked_at)}`,
  ].filter(Boolean);
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 px-4 py-3">
      <div className="min-w-0 flex-1 basis-64">
        <p className="flex items-center gap-2 font-medium">
          {provider.name} {provider.kind === "mock" && <MockBadge />}
        </p>
        <p className="text-sm text-muted-foreground">{facts.join(" · ")}</p>
        {provider.health_message && (
          <p className="text-sm text-destructive">{provider.health_message}</p>
        )}
      </div>
      {provider.kind !== "mock" && <Health provider={provider} />}
      {canManage && (
        <div className="flex items-center gap-2">
          {provider.kind !== "mock" && (
            <Button
              variant="outline"
              size="sm"
              disabled={check.isPending}
              onClick={() => check.mutate()}
            >
              {check.isPending ? "Checking…" : "Check connection"}
            </Button>
          )}
          {provider.key_last_four && (
            <Button variant="outline" size="sm" onClick={() => setReplacing(true)}>
              Replace key
            </Button>
          )}
          <ConfirmButton
            label="Remove"
            title={`Remove ${provider.name}?`}
            description="Its key and price settings are deleted. Agents that use it will fail until you choose another model."
            onConfirm={() => remove.mutate()}
          />
          <Switch
            aria-label={`Enable ${provider.name}`}
            checked={provider.enabled}
            onCheckedChange={(enabled) => toggle.mutate(enabled)}
          />
        </div>
      )}
      {replacing && <ReplaceKey provider={provider} onClose={() => setReplacing(false)} />}
    </li>
  );
}

function ModelCatalog({ providers, canManage }: { providers: Provider[]; canManage: boolean }) {
  const models = useModels();
  const [editing, setEditing] = useState<CatalogModel | null>(null);
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const names = new Map(providers.map((p) => [p.id, p.name]));
  if (models.error)
    return <ErrorState error={models.error} onRetry={() => void models.refetch()} />;
  if (!models.data) return <ListSkeleton />;
  if (models.data.length === 0)
    return (
      <p className="text-sm text-muted-foreground">
        Check a provider&apos;s connection to load its models.
      </p>
    );
  const show = (value: string | null) => (value === null ? "Not set" : `$${Number(value)}`);
  const words = search.toLowerCase().split(/\s+/);
  const found = models.data.filter((model) => {
    const text = `${model.model} ${model.display_name} ${names.get(model.provider_id)}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
  return (
    <>
      {models.data.length > PAGE_SIZE && (
        <Input
          type="search"
          aria-label="Search models"
          placeholder="Search models"
          className="mb-3 max-w-xs"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
        />
      )}
      <div className="overflow-x-auto rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Model</TableHead>
              <TableHead>Provider</TableHead>
              <TableHead className="text-right">Input</TableHead>
              <TableHead className="text-right">Output</TableHead>
              {canManage && <TableHead className="sr-only">Actions</TableHead>}
            </TableRow>
          </TableHeader>
          <TableBody>
            {found.slice(offset, offset + PAGE_SIZE).map((model) => (
              <TableRow key={model.id}>
                <TableCell className="font-mono text-[13px]">{model.model}</TableCell>
                <TableCell className="text-muted-foreground">{names.get(model.provider_id)}</TableCell>
                <TableCell className="text-right tabular-nums">{show(model.input_price)}</TableCell>
                <TableCell className="text-right tabular-nums">{show(model.output_price)}</TableCell>
                {canManage && (
                  <TableCell className="text-right">
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={`Edit price of ${model.model}`}
                      onClick={() => setEditing(model)}
                    >
                      Edit price
                    </Button>
                  </TableCell>
                )}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {found.length === 0 && (
        <p className="mt-3 text-sm text-muted-foreground">No model matches your search.</p>
      )}
      <Pagination offset={offset} total={found.length} onChange={setOffset} />
      {editing && <EditPrice model={editing} onClose={() => setEditing(null)} />}
    </>
  );
}

export default function IntegrationsPage() {
  const { can } = useSession();
  const canManage = can("providers:manage");
  const providers = useProviders();
  const [connecting, setConnecting] = useState(false);
  const connectButton = canManage && (
    <Button onClick={() => setConnecting(true)}>
      <Plus aria-hidden /> Connect provider
    </Button>
  );
  return (
    <>
      <PageHeader
        title="Integrations"
        description="Model providers available to this organization."
        actions={connectButton}
      />
      {providers.error ? (
        <ErrorState error={providers.error} onRetry={() => void providers.refetch()} />
      ) : !providers.data ? (
        <ListSkeleton />
      ) : providers.data.length === 0 ? (
        <EmptyState icon={Plug} title="No providers connected" action={connectButton}>
          {canManage
            ? "Connect OpenAI, Anthropic, Gemini, OpenRouter, Groq or Ollama. To explore without a key, use the mock provider."
            : "Ask an administrator to connect a model provider."}
        </EmptyState>
      ) : (
        <div className="space-y-8">
          <ul className="divide-y rounded-lg border">
            {providers.data.map((provider) => (
              <ProviderRow key={provider.id} provider={provider} canManage={canManage} />
            ))}
          </ul>
          <section aria-labelledby="catalog">
            <h2 id="catalog" className="font-medium">
              Model catalog
            </h2>
            <p className="mt-1 mb-3 text-sm text-muted-foreground">
              Prices are US dollars per million tokens. Runs on a model without a price show an
              unknown cost.
            </p>
            <ModelCatalog providers={providers.data} canManage={canManage} />
          </section>
        </div>
      )}
      {connecting && <ConnectProvider onClose={() => setConnecting(false)} />}
    </>
  );
}
