"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { Controller, useForm, useWatch } from "react-hook-form";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { Picker } from "@/components/picker";
import { TextField } from "@/components/text-field";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldLabel } from "@/components/ui/field";
import { api } from "@/lib/api";
import { useInvalidateMcp, useStdioOptions, type McpServer } from "@/lib/mcp";

const REMOTE = "remote";

const schema = z.object({
  source: z.string(),
  name: z.string().trim().min(1, "Enter a name.").max(120),
  url: z.string().trim(),
  auth_header: z.string().trim(),
  auth_value: z.string(),
  remove_credential: z.boolean(),
});
type Values = z.infer<typeof schema>;

/** Registers a server, or edits the one that is given. */
export function ServerForm({ server, onClose }: { server?: McpServer; onClose: () => void }) {
  const router = useRouter();
  const invalidate = useInvalidateMcp();
  const local = useStdioOptions();
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: {
      source: server?.stdio_id ?? REMOTE,
      name: server?.name ?? "",
      url: server?.url ?? "",
      auth_header: server?.auth_header ?? "Authorization",
      auth_value: "",
      remove_credential: false,
    },
  });
  const [source, removing] = useWatch({
    control: form.control,
    name: ["source", "remove_credential"],
  });
  const isRemote = source === REMOTE;
  const save = useMutation({
    mutationFn: async ({ name, url, auth_header, auth_value }: Values) => {
      const credential = auth_value ? { auth_header, auth_value } : {};
      if (server) {
        const kept = server.has_credential ? { auth_header, ...credential } : credential;
        const remote = { url, ...(removing ? { auth_value: null } : kept) };
        return api.patch<McpServer>(`/mcp-servers/${server.id}`, {
          name,
          ...(isRemote && remote),
        });
      }
      const created = await api.post<McpServer>(
        "/mcp-servers",
        isRemote ? { name, url, ...credential } : { name, transport: "stdio", stdio_id: source },
      );
      // The server is saved either way. Its page shows the state and offers another discovery.
      await api.post(`/mcp-servers/${created.id}/discover`).catch(() => null);
      return created;
    },
    onSuccess: async (saved) => {
      await invalidate();
      onClose();
      if (!server) router.push(`/mcp/${saved.id}`);
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={server ? `Edit ${server.name}` : "Register MCP server"}
      description={
        server ? undefined : "Its tools stay disabled until you review and enable each one."
      }
      submitLabel={server ? "Save" : "Register"}
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => {
        if (isRemote && !values.url)
          return form.setError("url", { message: "Enter the address of the server." });
        save.mutate(values);
      })}
    >
      {!server && Boolean(local.data?.length) && (
        <Controller
          control={form.control}
          name="source"
          render={({ field }) => (
            <Field>
              <FieldLabel htmlFor="source">Server</FieldLabel>
              <Picker
                id="source"
                value={field.value}
                onChange={field.onChange}
                options={[
                  { value: REMOTE, label: "Remote server (Streamable HTTP)" },
                  ...(local.data ?? []).map((option) => ({
                    value: option.id,
                    label: `Local: ${option.description || option.id}`,
                  })),
                ]}
              />
            </Field>
          )}
        />
      )}
      <TextField form={form} name="name" label="Name" autoFocus />
      {isRemote && (
        <>
          <TextField
            form={form}
            name="url"
            label="Address"
            type="url"
            placeholder="https://example.com/mcp"
            description="Must use https and be reachable from the internet."
          />
          {!removing && (
            <>
              <TextField form={form} name="auth_header" label="Credential header" />
              <TextField
                form={form}
                name="auth_value"
                label={server?.has_credential ? "New credential (optional)" : "Credential (optional)"}
                type="password"
                autoComplete="off"
                placeholder="Bearer …"
                description="The full header value. Stored encrypted; it cannot be viewed again."
              />
            </>
          )}
          {server?.has_credential && (
            <Controller
              control={form.control}
              name="remove_credential"
              render={({ field }) => (
                <Field orientation="horizontal">
                  <Checkbox
                    id="remove-credential"
                    checked={field.value}
                    onCheckedChange={field.onChange}
                  />
                  <FieldLabel htmlFor="remove-credential" className="font-normal">
                    Remove the stored credential
                  </FieldLabel>
                </Field>
              )}
            />
          )}
        </>
      )}
    </FormDialog>
  );
}
