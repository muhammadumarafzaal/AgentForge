"use client";

import { SearchPicker } from "@/components/search-picker";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "cn";

export type Option = { value: string; label: string };

/** More than this are hard to look through, so they can be searched. */
const SEARCH_FROM = 15;

/** A select that shows the option's label, for plain string values. */
export function Picker({
  value,
  onChange,
  options,
  placeholder = "Select…",
  className,
  ...props
}: {
  value: string | null;
  onChange: (value: string) => void;
  options: Option[];
  placeholder?: string;
  className?: string;
  id?: string;
  disabled?: boolean;
  "aria-label"?: string;
  "aria-invalid"?: boolean;
}) {
  if (options.length > SEARCH_FROM)
    return <SearchPicker {...{ value, onChange, options, placeholder, className }} {...props} />;
  return (
    <Select
      value={value}
      onValueChange={(next) => next !== null && onChange(next)}
      items={options}
      disabled={props.disabled}
    >
      <SelectTrigger className={cn("w-full", className)} {...props}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent alignItemWithTrigger={false} align="start">
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
