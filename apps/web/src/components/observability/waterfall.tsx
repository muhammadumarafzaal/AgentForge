"use client";

import { ChevronRight } from "lucide-react";
import { useMemo, useRef, useState, type KeyboardEvent } from "react";

import { SPAN_KINDS, SpanStatusLabel } from "@/components/observability/labels";
import { formatDuration } from "@/lib/format";
import {
  hasChildren,
  spanDuration,
  timeScale,
  visibleSpans,
  type Span,
  type SpanKind,
} from "@/lib/observability";
import { cn } from "cn";

const BARS: Partial<Record<SpanKind, string>> = {
  model: "bg-primary",
  embedding: "bg-primary",
  tool: "bg-running",
  mcp: "bg-running",
  retrieval: "bg-running",
};
const LEGEND = [
  { label: "Model", color: "bg-primary" },
  { label: "Tool or search", color: "bg-running" },
  { label: "Failed", color: "bg-destructive" },
  { label: "Waiting for a person", color: "bg-warning/50" },
];

function barColor(span: Span): string {
  if (span.status === "error" || span.status === "interrupted") return "bg-destructive";
  if (span.kind === "approval") return "bg-warning/50";
  return BARS[span.kind] ?? "bg-muted-foreground/40";
}

/** Every operation of a run, nested, on one time axis. A tree in the sense of the ARIA pattern:
 *  arrow keys move, open and close, and the detail follows the focus. */
export function Waterfall({
  spans,
  now,
  selected,
  onSelect,
}: {
  spans: Span[];
  /** Until when operations that have not ended are drawn. */
  now: number;
  selected: string;
  onSelect: (id: string, how: "pointer" | "keyboard") => void;
}) {
  const [closed, setClosed] = useState<ReadonlySet<string>>(new Set());
  const items = useRef(new Map<string, HTMLElement>());
  const scale = useMemo(() => timeScale(spans, now), [spans, now]);
  const parents = useMemo(
    () => new Set(spans.filter((_, index) => hasChildren(spans, index)).map(({ id }) => id)),
    [spans],
  );
  const visible = visibleSpans(spans, closed);
  // A closed ancestor can hide the selected span. The keyboard then starts at the top.
  const active = visible.some(({ id }) => id === selected) ? selected : visible[0]?.id;

  const toggle = (id: string, open: boolean) => {
    const next = new Set(closed);
    if (open) next.delete(id);
    else next.add(id);
    setClosed(next);
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    // The selection follows a moment later, so of two quick presses the second would miss it.
    const focused = visible.findIndex(({ id }) => items.current.get(id) === event.target);
    const index = focused >= 0 ? focused : visible.findIndex(({ id }) => id === active);
    const span = visible[index];
    if (!span) return;
    const open = parents.has(span.id) && !closed.has(span.id);
    let target: Span | undefined;
    switch (event.key) {
      case "ArrowDown":
        target = visible[index + 1];
        break;
      case "ArrowUp":
        target = visible[index - 1];
        break;
      case "Home":
        target = visible[0];
        break;
      case "End":
        target = visible.at(-1);
        break;
      case "ArrowRight":
        if (open) target = visible[index + 1];
        else if (parents.has(span.id)) toggle(span.id, true);
        break;
      case "ArrowLeft":
        if (open) toggle(span.id, false);
        else target = visible.find(({ id }) => id === span.parent_id);
        break;
      case "Enter":
      case " ":
        target = span;
        break;
      default:
        return;
    }
    event.preventDefault();
    if (!target) return;
    onSelect(target.id, "keyboard");
    items.current.get(target.id)?.focus();
  };

  return (
    <div className="rounded-lg border bg-card">
      <div
        className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b px-3 py-2 text-xs text-muted-foreground"
        aria-hidden
      >
        {LEGEND.map(({ label, color }) => (
          <span key={label} className="flex items-center gap-1.5">
            <span className={cn("size-2 rounded-xs", color)} /> {label}
          </span>
        ))}
      </div>
      <div role="tree" aria-label="Operations" onKeyDown={onKeyDown} className="p-1">
        {visible.map((span) => {
          const { label, icon: Icon } = SPAN_KINDS[span.kind];
          const from = scale.position(Date.parse(span.started_at));
          const to = scale.position(span.ended_at ? Date.parse(span.ended_at) : now);
          const expandable = parents.has(span.id);
          const isOpen = !closed.has(span.id);
          return (
            <div
              key={span.id}
              ref={(element) => {
                if (element) items.current.set(span.id, element);
                else items.current.delete(span.id);
              }}
              role="treeitem"
              aria-level={span.depth + 1}
              aria-selected={span.id === selected}
              aria-expanded={expandable ? isOpen : undefined}
              tabIndex={span.id === active ? 0 : -1}
              onClick={() => onSelect(span.id, "pointer")}
              className={cn(
                "grid cursor-pointer scroll-my-2 grid-cols-[minmax(0,1fr)_4.5rem] items-center gap-x-3 gap-y-1 rounded-md px-2 py-1.5 text-sm outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_4.5rem]",
                span.id === selected && "bg-accent",
              )}
            >
              <span
                className="flex min-w-0 items-center gap-1.5"
                style={{ paddingLeft: `${Math.min(span.depth, 6) * 0.875}rem` }}
              >
                <span
                  aria-hidden
                  onClick={(event) => {
                    if (!expandable) return;
                    event.stopPropagation();
                    toggle(span.id, !isOpen);
                  }}
                  className="-my-1 grid size-5 shrink-0 place-items-center"
                >
                  {expandable && (
                    <ChevronRight
                      className={cn("size-4 text-muted-foreground", isOpen && "rotate-90")}
                    />
                  )}
                </span>
                <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                <span className="sr-only">{label}: </span>
                <span className="truncate">{span.name}</span>
                {span.status !== "ok" && (
                  <span className="shrink-0 [&>span]:text-xs [&_svg]:size-3.5">
                    <span className="sr-only">, </span>
                    <SpanStatusLabel status={span.status} />
                  </span>
                )}
              </span>
              <span
                aria-hidden
                className="relative order-last col-span-full h-1.5 rounded-full bg-muted sm:order-none sm:col-span-1 sm:h-2"
              >
                <span
                  className={cn("absolute inset-y-0 min-w-1 rounded-full", barColor(span))}
                  style={{
                    left: `${Math.min(99, from * 100)}%`,
                    width: `${Math.max(0, to - from) * 100}%`,
                  }}
                />
              </span>
              <span className="text-right text-muted-foreground tabular-nums">
                <span className="sr-only">, </span>
                {formatDuration(spanDuration(span))}
              </span>
            </div>
          );
        })}
      </div>
      {scale.shortened && (
        <p className="border-t px-3 py-2 text-xs text-muted-foreground">
          Time spent waiting for a person is drawn shorter than it was.
        </p>
      )}
    </div>
  );
}
