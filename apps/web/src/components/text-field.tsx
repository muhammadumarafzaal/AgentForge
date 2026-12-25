"use client";

import { useId, type ComponentProps, type ReactNode } from "react";
import type { FieldValues, Path, UseFormReturn } from "react-hook-form";

import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

type Props<T extends FieldValues> = {
  // The transformed output type does not matter to a field.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  form: UseFormReturn<T, any, any>;
  name: Path<T>;
  label: string;
  description?: ReactNode;
  multiline?: boolean;
  /** Registers the value as a number; an empty input becomes null. */
  numeric?: boolean;
} & Omit<ComponentProps<"input">, "form" | "name">;

/** A labelled input wired to React Hook Form, with its error announced to screen readers. */
export function TextField<T extends FieldValues>({
  form,
  name,
  label,
  description,
  multiline,
  numeric,
  ...props
}: Props<T>) {
  const { error } = form.getFieldState(name, form.formState);
  // Not the name of the field: a page and a dialog above it can both have a "name".
  const id = useId();
  const shared = {
    id,
    "aria-invalid": Boolean(error),
    "aria-describedby": error ? `${id}-error` : description ? `${id}-help` : undefined,
    ...form.register(name, {
      setValueAs: numeric
        ? (value) => (value === "" || value === null ? null : Number(value))
        : undefined,
    }),
  };
  return (
    <Field data-invalid={Boolean(error)}>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      {multiline ? (
        <Textarea
          {...shared}
          className={props.className}
          placeholder={props.placeholder}
          disabled={props.disabled}
          spellCheck={props.spellCheck}
        />
      ) : (
        <Input
          {...props}
          {...shared}
          {...(numeric && { type: "number", inputMode: "decimal", step: "any" })}
        />
      )}
      {error ? (
        <FieldError id={`${id}-error`}>{error.message}</FieldError>
      ) : (
        description && <FieldDescription id={`${id}-help`}>{description}</FieldDescription>
      )}
    </Field>
  );
}
