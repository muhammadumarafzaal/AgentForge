"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { FormDialog } from "@/components/form-dialog";
import { TextField } from "@/components/text-field";
import { api } from "@/lib/api";
import { formatAmount, LIMITS, type LimitName, type UsageLimit } from "@/lib/usage";

const positive = z.number("Enter a number.").positive("Must be more than zero.");
const whole = positive.int("Enter a whole number.").nullable();
const schema = z.object({
  max_concurrent_runs: whole,
  max_daily_runs: whole,
  max_monthly_runs: whole,
  max_monthly_tokens: whole,
  max_monthly_cost_usd: positive.multipleOf(0.01, "Use at most two decimals.").nullable(),
} satisfies Record<LimitName, z.ZodType>);
type Values = z.infer<typeof schema>;

export function LimitsForm({ limits, onClose }: { limits: UsageLimit[]; onClose: () => void }) {
  const queryClient = useQueryClient();
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: Object.fromEntries(
      limits.map(({ name, own_limit }) => [name, own_limit === null ? null : Number(own_limit)]),
    ),
  });
  const save = useMutation({
    mutationFn: (values: Values) => api.put("/usage/limits", values),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["usage"] });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Set your own limits"
      description="New runs are refused once a limit is reached. Runs that have already started finish. Leave a field empty for no limit of your own."
      submitLabel="Save limits"
      pending={save.isPending}
      error={save.error}
      onSubmit={form.handleSubmit((values) => save.mutate(values))}
    >
      {limits.map(({ name, plan_limit }) => (
        <TextField
          key={name}
          form={form}
          name={name}
          label={LIMITS[name].limit}
          description={
            plan_limit === null ? undefined : `The plan allows ${formatAmount(name, plan_limit)}.`
          }
          numeric
        />
      ))}
    </FormDialog>
  );
}
