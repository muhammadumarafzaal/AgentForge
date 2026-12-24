"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { TextField } from "@/components/text-field";
import { Button } from "@/components/ui/button";
import { FieldError, FieldGroup } from "@/components/ui/field";
import { api, errorMessage, type Session } from "@/lib/api";
import { safeNext } from "@/lib/navigation";

const login = z.object({
  name: z.string(),
  email: z.email("Enter a valid email address."),
  password: z.string().min(1, "Enter your password."),
});
const register = login.extend({
  name: z.string().trim().min(1, "Enter your name.").max(120),
  password: z.string().min(10, "Use at least 10 characters.").max(128),
});

export function AuthForm({ mode }: { mode: "login" | "register" }) {
  const isLogin = mode === "login";
  const router = useRouter();
  const queryClient = useQueryClient();
  const next = useSearchParams().get("next");
  const form = useForm({
    resolver: zodResolver(isLogin ? login : register),
    defaultValues: { name: "", email: "", password: "" },
  });
  const submit = useMutation({
    mutationFn: ({ name, email, password }: z.infer<typeof register>) =>
      api.post<Session>(
        `/auth/${mode}`,
        isLogin ? { email, password } : { name, email, password },
      ),
    onSuccess: () => {
      queryClient.clear();
      router.replace(safeNext(next));
    },
  });
  const options = useQuery({
    queryKey: ["auth-options"],
    queryFn: () => api.get<{ password_recovery: boolean }>("/auth/options"),
    enabled: isLogin,
  });
  const other = `${isLogin ? "/register" : "/login"}${next ? `?next=${encodeURIComponent(next)}` : ""}`;

  return (
    <>
      <h1 className="text-xl font-semibold tracking-tight">
        {isLogin ? "Sign in" : "Create your account"}
      </h1>
      <form
        className="mt-6"
        noValidate
        onSubmit={form.handleSubmit((values) => submit.mutate(values))}
      >
        <FieldGroup>
          {!isLogin && (
            <TextField form={form} name="name" label="Name" autoComplete="name" autoFocus />
          )}
          <TextField
            form={form}
            name="email"
            label="Email"
            type="email"
            autoComplete="email"
            autoFocus={isLogin}
          />
          <TextField
            form={form}
            name="password"
            label="Password"
            type="password"
            autoComplete={isLogin ? "current-password" : "new-password"}
            description={isLogin ? undefined : "At least 10 characters."}
          />
          {submit.error && <FieldError>{errorMessage(submit.error)}</FieldError>}
          <Button type="submit" size="lg" disabled={submit.isPending || submit.isSuccess}>
            {isLogin ? "Sign in" : "Create account"}
          </Button>
        </FieldGroup>
      </form>
      <p className="mt-6 text-sm text-muted-foreground">
        {isLogin ? "New to AgentForge?" : "Already have an account?"}{" "}
        <Link href={other} className="text-foreground underline underline-offset-4">
          {isLogin ? "Create an account" : "Sign in"}
        </Link>
      </p>
      {options.data?.password_recovery && (
        <p className="mt-2 text-sm">
          <Link href="/forgot" className="underline underline-offset-4">
            Forgot your password?
          </Link>
        </p>
      )}
    </>
  );
}
