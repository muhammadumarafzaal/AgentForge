import { describe, expect, it } from "vitest";

import {
  errorRate,
  formatRate,
  timeScale,
  traceQuery,
  visibleSpans,
  type Span,
  type SpanKind,
} from "@/lib/observability";

const NOW = Date.parse("2026-03-10T12:00:00Z");
const SECOND = 1000;

function span(id: string, depth: number, kind: SpanKind, from: number, to: number | null): Span {
  const iso = (offset: number) => new Date(NOW + offset * SECOND).toISOString();
  return {
    id,
    parent_id: null,
    depth,
    kind,
    name: id,
    status: "ok",
    started_at: iso(from),
    ended_at: to === null ? null : iso(to),
    error_code: null,
    error_message: null,
    input_tokens: null,
    output_tokens: null,
    cost_usd: null,
    cost_unknown: false,
    attributes: {},
    agent_run_id: null,
    approval_id: null,
  };
}

describe("trace filters", () => {
  it("pass on the experiment", () => {
    expect(query("experiment_id=e1")).toMatchObject({ experiment_id: "e1" });
  });

  const query = (address: string) => Object.fromEntries(traceQuery(new URLSearchParams(address), NOW));

  it("looks at the last seven days by default", () => {
    expect(query("")).toEqual({ since: "2026-03-03T12:00:00.000Z" });
    expect(query("range=nonsense")).toEqual({ since: "2026-03-03T12:00:00.000Z" });
    expect(query("range=1h")).toEqual({ since: "2026-03-10T11:00:00.000Z" });
  });

  it("passes on filters it knows and nothing else", () => {
    expect(query("range=24h&status=failed&tab=traces&model=&cursor=x")).toEqual({
      since: "2026-03-09T12:00:00.000Z",
      status: "failed",
    });
    expect(query("text=a").text).toBeUndefined();
    expect(query("text=ab").text).toBe("ab");
  });

  it("always has a start time for a text search, because the API needs one", () => {
    expect(query("range=custom&until=2026-03-09T00:00:00Z")).toEqual({
      until: "2026-03-09T00:00:00.000Z",
    });
    expect(query("range=custom&text=refund").since).toBeDefined();
    expect(query("range=custom&since=2026-01-01T00:00:00Z&text=refund").since).toBe(
      "2026-01-01T00:00:00.000Z",
    );
  });
});

describe("waterfall", () => {
  const spans = [
    span("run", 0, "workflow", 0, 10),
    span("step", 1, "step", 0, 4),
    span("agent", 2, "agent", 0, 4),
    span("call", 3, "model", 1, 4),
    span("last", 1, "step", 5, 10),
  ];
  const shown = (...closed: string[]) =>
    visibleSpans(spans, new Set(closed)).map(({ id }) => id);

  it("hides everything inside a closed span and nothing after it", () => {
    expect(shown()).toEqual(["run", "step", "agent", "call", "last"]);
    expect(shown("step")).toEqual(["run", "step", "last"]);
    expect(shown("step", "agent")).toEqual(["run", "step", "last"]);
    expect(shown("agent")).toEqual(["run", "step", "agent", "last"]);
    expect(shown("run")).toEqual(["run"]);
  });

  it("places moments in proportion to time", () => {
    const { position, shortened } = timeScale(spans, NOW);
    expect(position(NOW)).toBe(0);
    expect(position(NOW + 5 * SECOND)).toBeCloseTo(0.5);
    expect(position(NOW + 10 * SECOND)).toBe(1);
    expect(position(NOW + 99 * SECOND)).toBe(1);
    expect(shortened).toBe(false);
  });

  it("draws a day of waiting shorter, and keeps the order of everything else", () => {
    const day = 86_400;
    const paused = [
      span("run", 0, "agent", 0, day + 10),
      span("before", 1, "model", 0, 5),
      span("wait", 1, "approval", 5, day + 5),
      span("after", 1, "model", day + 5, day + 10),
    ];
    const { position, shortened } = timeScale(paused, NOW);
    expect(shortened).toBe(true);
    const at = (seconds: number) => position(NOW + seconds * SECOND);
    expect(at(5)).toBeCloseTo(0.5 / 1.06);
    expect(at(day + 5)).toBeCloseTo(0.56 / 1.06);
    expect(at(day + 10)).toBe(1);
  });

  it("does not shorten a wait while another branch works", () => {
    const parallel = [
      span("run", 0, "workflow", 0, 1000),
      span("wait", 1, "approval", 1, 999),
      span("call", 1, "tool", 500, 501),
    ];
    expect(timeScale(parallel, NOW).shortened).toBe(false);
  });

  it("draws what has not ended up to now", () => {
    const { position } = timeScale([span("run", 0, "agent", -10, null)], NOW);
    expect(position(NOW)).toBe(1);
    expect(position(NOW - 5 * SECOND)).toBeCloseTo(0.5);
  });
});

describe("error rate", () => {
  it("is unknown without a finished run", () => {
    expect(formatRate(errorRate({ succeeded: 0, failed: 0 }))).toBe("–");
  });

  it("does not round a few errors away", () => {
    expect(formatRate(errorRate({ succeeded: 997, failed: 3 }))).toBe("0.3%");
    expect(formatRate(errorRate({ succeeded: 1, failed: 1 }))).toBe("50%");
    expect(formatRate(errorRate({ succeeded: 3, failed: 0 }))).toBe("0%");
  });
});
