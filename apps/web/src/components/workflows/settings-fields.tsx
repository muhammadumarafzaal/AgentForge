"use client";

import { Braces } from "lucide-react";
import { createContext, useContext, useId, useRef, type ReactNode } from "react";

import { Picker, type Option } from "@/components/picker";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import type { WorkflowProblem } from "@/lib/api";
import type { Reference } from "@/lib/workflow";

/** The problems of the selected node, and the values its fields can refer to. */
export const SettingsContext = createContext<{
  problems: WorkflowProblem[];
  references: Reference[];
}>({ problems: [], references: [] });

/** The first problem the server found in a setting or anything inside it. */
export function useProblem(field: string): string | undefined {
  const { problems } = useContext(SettingsContext);
  return problems.find((p) => p.field === field || p.field?.startsWith(`${field}.`))?.message;
}

type Shared = { label: string; field: string; description?: ReactNode };

function Setting({
  id,
  label,
  error,
  description,
  action,
  children,
}: {
  id: string;
  label: string;
  error?: string;
  description?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Field data-invalid={Boolean(error)}>
      <div className="flex min-h-6 items-center justify-between">
        <FieldLabel htmlFor={id}>{label}</FieldLabel>
        {action}
      </div>
      {children}
      {error ? (
        <FieldError id={`${id}-error`}>{error}</FieldError>
      ) : (
        description && <FieldDescription id={`${id}-help`}>{description}</FieldDescription>
      )}
    </Field>
  );
}

const described = (id: string, error?: string, description?: ReactNode) => ({
  id,
  "aria-invalid": Boolean(error),
  "aria-describedby": error ? `${id}-error` : description ? `${id}-help` : undefined,
});

export function TextSetting({
  label,
  field,
  description,
  value,
  onChange,
  onBlur,
  multiline,
  template,
  placeholder,
}: Shared & {
  value: string;
  onChange: (value: string) => void;
  onBlur?: () => void;
  multiline?: boolean;
  /** Offers the values of earlier steps to insert. */
  template?: boolean;
  placeholder?: string;
}) {
  const id = useId();
  const error = useProblem(field);
  const { references } = useContext(SettingsContext);
  const input = useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  const shared = {
    ...described(id, error, description),
    ref: input,
    value,
    placeholder,
    onBlur,
    onChange: (event: { target: { value: string } }) => onChange(event.target.value),
  };
  const insert = (reference: string) => {
    const text = `{{ ${reference} }}`;
    const start = input.current?.selectionStart ?? value.length;
    const end = input.current?.selectionEnd ?? start;
    onChange(value.slice(0, start) + text + value.slice(end));
  };
  return (
    <Setting
      id={id}
      label={label}
      error={error}
      description={description}
      action={
        template &&
        references.length > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<Button type="button" variant="ghost" size="xs" aria-label={`Insert a value into ${label}`} />}
            >
              <Braces aria-hidden /> Insert value
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-64">
              <DropdownMenuGroup>
                <DropdownMenuLabel>From earlier steps</DropdownMenuLabel>
                {references.map((reference) => (
                  <DropdownMenuItem key={reference.value} onClick={() => insert(reference.value)}>
                    <span className="min-w-0">
                      <span className="block truncate">{reference.label}</span>
                      <span className="block truncate font-mono text-xs text-muted-foreground">
                        {reference.value}
                      </span>
                    </span>
                  </DropdownMenuItem>
                ))}
              </DropdownMenuGroup>
            </DropdownMenuContent>
          </DropdownMenu>
        )
      }
    >
      {multiline ? (
        <Textarea {...shared} className="min-h-24 font-mono text-[13px] leading-relaxed" />
      ) : (
        <Input {...shared} />
      )}
    </Setting>
  );
}

export function NumberSetting({
  label,
  field,
  description,
  value,
  onChange,
  min,
  max,
  step,
}: Shared & {
  value: number;
  onChange: (value: number) => void;
  min: number;
  max: number;
  step?: number;
}) {
  const id = useId();
  const error = useProblem(field);
  return (
    <Setting id={id} label={label} error={error} description={description}>
      <Input
        {...described(id, error, description)}
        type="number"
        min={min}
        max={max}
        step={step}
        // Uncontrolled, so the field can be empty while a new number is typed.
        key={value}
        defaultValue={value}
        onBlur={(event) => {
          const typed = event.target.valueAsNumber;
          const next = Number.isNaN(typed) ? value : Math.min(max, Math.max(min, typed));
          event.target.value = String(next);
          if (next !== value) onChange(next);
        }}
      />
    </Setting>
  );
}

export function ChoiceSetting({
  label,
  field,
  description,
  value,
  onChange,
  options,
  placeholder,
}: Shared & {
  value: string | null;
  onChange: (value: string) => void;
  options: Option[];
  placeholder?: string;
}) {
  const id = useId();
  const error = useProblem(field);
  return (
    <Setting id={id} label={label} error={error} description={description}>
      <Picker
        id={id}
        value={value}
        onChange={onChange}
        options={options}
        placeholder={placeholder}
        aria-invalid={Boolean(error)}
      />
    </Setting>
  );
}

/** An input for a reference such as nodes.agent.text, with the known ones as suggestions. */
export function ReferenceSetting({
  label,
  field,
  value,
  onChange,
}: Shared & { value: string; onChange: (value: string) => void }) {
  const id = useId();
  const error = useProblem(field);
  const { references } = useContext(SettingsContext);
  return (
    <Setting id={id} label={label} error={error}>
      <Input
        {...described(id, error)}
        list={`${id}-known`}
        className="font-mono text-[13px]"
        placeholder={references[0]?.value ?? "input.name"}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <datalist id={`${id}-known`}>
        {references.map((reference) => (
          <option key={reference.value} value={reference.value}>
            {reference.label}
          </option>
        ))}
      </datalist>
    </Setting>
  );
}
