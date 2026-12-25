"use client";

import { Picker } from "@/components/picker";
import { useProjects } from "@/lib/queries";

export function ProjectFilter({
  value,
  onChange,
}: {
  value: string | undefined;
  onChange: (projectId: string | undefined) => void;
}) {
  const projects = useProjects();
  return (
    <Picker
      aria-label="Project"
      className="w-48"
      value={value ?? "all"}
      onChange={(next) => onChange(next === "all" ? undefined : next)}
      options={[
        { value: "all", label: "All projects" },
        ...(projects.data?.items ?? []).map((p) => ({ value: p.id, label: p.name })),
      ]}
    />
  );
}

const STATES = [
  { value: "active", label: "Active" },
  { value: "archived", label: "Archived" },
];

export function ArchiveFilter({
  archived,
  onChange,
}: {
  archived: boolean;
  onChange: (archived: boolean) => void;
}) {
  return (
    <Picker
      aria-label="State"
      className="w-32"
      value={archived ? "archived" : "active"}
      onChange={(next) => onChange(next === "archived")}
      options={STATES}
    />
  );
}
