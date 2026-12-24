"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { FieldError, FieldGroup } from "@/components/ui/field";
import { api, errorMessage } from "@/lib/api";

const schema = z.object({ email: z.email("Enter a valid email address.") });

export default function ForgotPasswordPage() {
  const form = useForm({ resolver: zodResolver(schema), defaultValues: { email: "" } });
  const send = useMutation({
    mutationFn: (values: z.infer<typeof schema>) => api.post("/auth/password/forgot", values),
  });
  return (
    <>
      <h1 className="text-xl font-semibold tracking-tight">Reset your password</h1>
      {send.isSuccess ? (
        <p role="status" className="mt-4 text-sm text-muted-foreground">
          If an account uses {form.getValues("email")}, a link is on its way. It works for 30
          minutes.
        </p>
      ) : (
        <form
          className="mt-6"
          noValidate
          onSubmit={form.handleSubmit((values) => send.mutate(values))}
        >
          <FieldGroup>
            <TextField
              form={form}
              name="email"
              label="Email"
              type="email"
              autoComplete="email"
              autoFocus
            />
            {send.error && <FieldError>{errorMessage(send.error)}</FieldError>}
            <Button type="submit" size="lg" disabled={send.isPending}>
              Send link
            </Button>
          </FieldGroup>
        </form>
      )}
      <p className="mt-6 text-sm">
        <Link href="/login" className="underline underline-offset-4">
          Back to sign in
        </Link>
      </p>
    </>
  );
}
