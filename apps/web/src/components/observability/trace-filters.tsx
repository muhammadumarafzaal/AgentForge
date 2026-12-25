"use client";

import { useQuery } from "@tanstack/react-query";
import { SlidersHorizontal } from "lucide-react";
import { useEffect, useId, useRef, useState, type ComponentProps, type ReactNode } from "react";

import { Picker, type Option } from "@/components/picker";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, type Page } from "@/lib/api";
import {
  DEFAULT_RANGE,
  FILTERS,
  RANGES,
  useTraceNames,
  useTraceOwners,
  type FilterName,
} from "@/lib/observability";
import { useProjects } from "@/lib/queries";

type Change = (changes: Record<string, string | null>) => void;

const STATUSES = [
  { value: "queued", label: "Queued" },
  { value: "running", label: "Running" },
  { value: "waiting_approval", label: "Waiting for approval" },
  { value: "succeeded", label: "Succeeded" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];
export const MODES = [
  { value: "false", label: "Real models only" },
  { value: "true", label: "Mock model only" },
];

/** Filters that are always in view, or that the list explains. The others are behind a button. */
const BASIC: FilterName[] = ["text", "status", "experiment_id"];

/** An empty value would show the placeholder instead of the option. */
const ANY = "any";

export function Choice({
  label,
  any,
  value,
  options,
  onChange,
  className,
}: {
  label: string;
  /** What the option that filters nothing is called. */
  any: string;
  value: string | null;
  options: Option[];
  onChange: (value: string | null) => void;
  className?: string;
}) {
  const known = !value || options.some((option) => option.value === value);
  return (
    <Picker
      aria-label={label}
      className={className}
      value={value ?? ANY}
      onChange={(next) => onChange(next === ANY ? null : next)}
      options={[
        { value: ANY, label: any },
        ...options,
        // For example a model that has not been used lately, from a link.
        ...(known ? [] : [{ value, label: value }]),
      ]}
    />
  );
}

/** Applies what was typed once the person pauses. */
function Typed({
  value,
  onChange,
  ...props
}: { value: string; onChange: (value: string) => void } & Omit<
  ComponentProps<"input">,
  "value" | "onChange" | "defaultValue"
>) {
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  return (
    <Input
      {...props}
      defaultValue={value}
      onChange={(event) => {
        const typed = event.target.value;
        clearTimeout(timer.current);
        timer.current = setTimeout(() => onChange(typed.trim()), 400);
      }}
    />
  );
}

function Labelled({ label, children }: { label: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children(id)}
    </div>
  );
}

/** The versions of the chosen agent or workflow. */
function VersionChoice({
  owner,
  id,
  value,
  onChange,
}: {
  owner: "agents" | "workflows";
  id: string;
  value: string | null;
  onChange: (value: string | null) => void;
}) {
  const versions = useQuery({
    queryKey: [owner, id, "versions"],
    queryFn: () => api.get<Page<{ id: string; number: number }>>(`/${owner}/${id}/versions?limit=100`),
  });
  return (
    <Choice
      label="Version"
      any="Any version"
      value={value}
      onChange={onChange}
      options={(versions.data?.items ?? []).map((v) => ({ value: v.id, label: `Version ${v.number}` }))}
    />
  );
}

/** A moment as the value of an input of the type datetime-local. */
function localTime(iso: string | null): string {
  const time = Date.parse(iso ?? "");
  if (Number.isNaN(time)) return "";
  return new Date(time - new Date(time).getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

export function TraceFilters({ params, change }: { params: URLSearchParams; change: Change }) {
  const projects = useProjects();
  const names = useTraceNames();
  const { agents, workflows } = useTraceOwners();
  // Counts how often the filters were cleared. Inputs with an own state start again.
  const [cleared, setCleared] = useState(0);
  const active = FILTERS.filter((name) => params.get(name));
  const advanced = active.filter((name) => !BASIC.includes(name));
  const [open, setOpen] = useState(advanced.length > 0);
  const range = params.get("range") ?? DEFAULT_RANGE;
  const set = (name: FilterName) => (value: string | null) => change({ [name]: value });
  const named = (items: { id: string; name: string }[] | undefined): Option[] =>
    (items ?? []).map((item) => ({ value: item.id, label: item.name }));
  const plain = (values: string[] | undefined): Option[] =>
    (values ?? []).map((value) => ({ value, label: value }));
  return (
    <search className="mb-4 block space-y-3">
      <div className="flex flex-wrap gap-2" key={cleared}>
        <Typed
          type="search"
          aria-label="Search in input and output"
          placeholder="Search in input and output"
          className="w-full sm:w-64"
          maxLength={200}
          value={params.get("text") ?? ""}
          onChange={set("text")}
        />
        <Picker
          aria-label="Period"
          className="w-40"
          value={range}
          onChange={(value) =>
            change({
              range: value,
              // Begin with a period that finds something.
              since: value === "custom" ? new Date(Date.now() - 7 * 86_400_000).toISOString() : null,
              until: null,
            })
          }
          options={[...RANGES]}
        />
        <Choice
          label="Status"
          any="Any status"
          className="w-44"
          value={params.get("status")}
          onChange={set("status")}
          options={STATUSES}
        />
        <Button
          variant="outline"
          aria-expanded={open}
          aria-controls="more-filters"
          onClick={() => setOpen(!open)}
        >
          <SlidersHorizontal aria-hidden />
          Filters{advanced.length > 0 && ` (${advanced.length})`}
        </Button>
        {active.length > 0 && (
          <Button
            variant="ghost"
            onClick={() => {
              setCleared(cleared + 1);
              change(Object.fromEntries(FILTERS.map((name) => [name, null])));
            }}
          >
            Clear filters
          </Button>
        )}
      </div>
      {range === "custom" && (
        <div className="flex flex-wrap gap-3">
          {(["since", "until"] as const).map((name) => (
            <Labelled key={name} label={name === "since" ? "From" : "To"}>
              {(id) => (
                <Input
                  id={id}
                  type="datetime-local"
                  className="w-52"
                  defaultValue={localTime(params.get(name))}
                  onChange={(event) => {
                    const time = Date.parse(event.target.value);
                    change({ [name]: Number.isNaN(time) ? null : new Date(time).toISOString() });
                  }}
                />
              )}
            </Labelled>
          ))}
        </div>
      )}
      {open && (
        <div
          key={`more-${cleared}`}
          id="more-filters"
          className="grid items-end gap-3 rounded-lg border bg-card p-4 sm:grid-cols-2 lg:grid-cols-4"
        >
          <Choice
            label="Project"
            any="All projects"
            value={params.get("project_id")}
            onChange={set("project_id")}
            options={named(projects.data?.items)}
          />
          <Choice
            label="Agent"
            any="Any agent"
            value={params.get("agent_id")}
            onChange={(value) => change({ agent_id: value, agent_version_id: null })}
            options={named(agents.data?.items)}
          />
          <Choice
            label="Workflow"
            any="Any workflow"
            value={params.get("workflow_id")}
            onChange={(value) => change({ workflow_id: value, workflow_version_id: null })}
            options={named(workflows.data?.items)}
          />
          {params.get("agent_id") && (
            <VersionChoice
              owner="agents"
              id={params.get("agent_id")!}
              value={params.get("agent_version_id")}
              onChange={set("agent_version_id")}
            />
          )}
          {params.get("workflow_id") && (
            <VersionChoice
              owner="workflows"
              id={params.get("workflow_id")!}
              value={params.get("workflow_version_id")}
              onChange={set("workflow_version_id")}
            />
          )}
          <Choice
            label="Model"
            any="Any model"
            value={params.get("model")}
            onChange={set("model")}
            options={plain(names.data?.models)}
          />
          <Choice
            label="Tool"
            any="Any tool"
            value={params.get("tool")}
            onChange={set("tool")}
            options={plain(names.data?.tools)}
          />
          <Choice
            label="Mock or real"
            any="Mock and real"
            value={params.get("mock")}
            onChange={set("mock")}
            options={MODES}
          />
          <Labelled label="Error code">
            {(id) => (
              <Typed
                id={id}
                placeholder="provider_timeout"
                className="font-mono"
                maxLength={200}
                value={params.get("error_code") ?? ""}
                onChange={set("error_code")}
              />
            )}
          </Labelled>
          <Labelled label="Active for at least (seconds)">
            {(id) => (
              <Typed
                id={id}
                type="number"
                min={0}
                step="any"
                value={
                  params.get("min_duration_ms")
                    ? String(Number(params.get("min_duration_ms")) / 1000)
                    : ""
                }
                onChange={(value) =>
                  change({
                    min_duration_ms:
                      Number(value) > 0 ? String(Math.round(Number(value) * 1000)) : null,
                  })
                }
              />
            )}
          </Labelled>
          <Labelled label="Cost of at least (US dollars)">
            {(id) => (
              <Typed
                id={id}
                type="number"
                min={0}
                step="any"
                value={params.get("min_cost_usd") ?? ""}
                onChange={(value) => change({ min_cost_usd: Number(value) > 0 ? value : null })}
              />
            )}
          </Labelled>
        </div>
      )}
    </search>
  );
}
