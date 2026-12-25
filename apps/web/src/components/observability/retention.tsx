"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useRetention } from "@/lib/observability";
import { useSession } from "@/lib/session";

const schema = z.object({
  days: z
    .number("Enter a number.")
    .int("Enter a whole number.")
    .min(1, "Keep runs for at least one day.")
    .max(3650, "Enter at most 3650 days.")
    .nullable(),
});
type Values = z.infer<typeof schema>;

function RetentionForm({ days, onClose }: { days: number | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { days } });
  const save = useMutation({
    mutationFn: (values: Values) => api.put("/observability/retention", values),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["retention"] });
      toast.success("Saved");
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="How long runs are kept"
      description="Finished runs that are older are deleted for good, with their input, output and trace. This includes runs that exist now, within an hour. Runs of experiments are kept, because they belong to their experiment. Usage totals, memory and the audit log stay too."
      submitLabel="Save"
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      <TextField
        form={form}
        name="days"
        label="Days"
        description="Leave this empty to keep runs until somebody deletes them."
        numeric
      />
    </FormDialog>
  );
}

export function RetentionButton() {
  const { can } = useSession();
  const { data } = useRetention();
  const [editing, setEditing] = useState(false);
  if (!data || !can("org:manage")) return null;
  return (
    <>
      <Button variant="outline" onClick={() => setEditing(true)}>
        Set retention
      </Button>
      {editing && <RetentionForm days={data.days} onClose={() => setEditing(false)} />}
    </>
  );
}
