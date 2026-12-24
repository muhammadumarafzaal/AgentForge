"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { FieldError, FieldGroup } from "@/components/ui/field";
import { api, errorMessage } from "@/lib/api";

const schema = z.object({
  new_password: z.string().min(10, "Use at least 10 characters.").max(128),
});

export default function ResetPasswordPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const form = useForm({ resolver: zodResolver(schema), defaultValues: { new_password: "" } });
  const reset = useMutation({
    mutationFn: (values: z.infer<typeof schema>) =>
      // The token sits in the URL fragment, which browsers never send to a server.
      api.post("/auth/password/reset", { ...values, token: window.location.hash.slice(1) }),
    onSuccess: () => {
      queryClient.clear();
      toast.success("Password changed. Sign in with the new one.");
      router.replace("/login");
    },
  });
  return (
    <>
      <h1 className="text-xl font-semibold tracking-tight">Choose a new password</h1>
      <form
        className="mt-6"
        noValidate
        onSubmit={form.handleSubmit((values) => reset.mutate(values))}
      >
        <FieldGroup>
          <TextField
            form={form}
            name="new_password"
            label="New password"
            type="password"
            autoComplete="new-password"
            description="At least 10 characters. Every device will be signed out."
            autoFocus
          />
          {reset.error && <FieldError>{errorMessage(reset.error)}</FieldError>}
          <Button type="submit" size="lg" disabled={reset.isPending || reset.isSuccess}>
            Change password
          </Button>
        </FieldGroup>
      </form>
      <p className="mt-6 text-sm">
        <Link href="/forgot" className="underline underline-offset-4">
          Request a new link
        </Link>
      </p>
    </>
  );
}
