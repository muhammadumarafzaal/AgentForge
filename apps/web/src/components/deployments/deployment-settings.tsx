"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { requestsPerMinute } from "@/components/deployments/deploy-form";
import { FormDialog } from "@/components/form-dialog";
import { TextField } from "@/components/text-field";
import { api } from "@/lib/api";
import { useInvalidate, type Deployment } from "@/lib/deployments";

const schema = z.object({
  name: z.string().trim().min(1, "Enter a name.").max(120),
  requests_per_minute: requestsPerMinute,
});

export function DeploymentSettings({
  deployment,
  onClose,
}: {
  deployment: Deployment;
  onClose: () => void;
}) {
  const invalidate = useInvalidate("deployments");
  const form = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
    defaultValues: {
      name: deployment.name,
      requests_per_minute: deployment.requests_per_minute,
    },
  });
  const save = useMutation({
    mutationFn: (values: z.infer<typeof schema>) =>
      api.patch(`/deployments/${deployment.id}`, values),
    onSuccess: async () => {
      await invalidate();
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Edit deployment"
      submitLabel="Save"
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <TextField form={form} name="name" label="Name" />
      <TextField
        form={form}
        name="requests_per_minute"
        label="Calls per minute"
        description="Applies to all API keys together."
        numeric
      />
    </FormDialog>
  );
}
