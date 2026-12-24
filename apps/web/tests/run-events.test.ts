import { describe, expect, it } from "vitest";

import { initialRun, runReducer } from "@/lib/run-events";

const play = (...events: [string, object][]) =>
  events.reduce(
    (state, [type, data]) => runReducer(state, { event: { type, data: JSON.stringify(data) } }),
    initialRun,
  );

describe("runReducer", () => {
  it("joins text and keeps separate model turns apart", () => {
    const run = play(
      ["run.started", {}],
      ["text.delta", { text: "Let me " }],
      ["text.delta", { text: "check." }],
      ["model.completed", {}],
      ["tool.started", { call_id: "1", name: "calculator", arguments: { expression: "1" } }],
      ["tool.completed", { call_id: "1", status: "succeeded", output: "1", latency_ms: 2 }],
      ["text.delta", { text: "It is 1." }],
      ["model.completed", {}],
      ["run.succeeded", { output: "It is 1.", error_code: null }],
    );
    expect(run.status).toBe("succeeded");
    expect(run.steps.map((s) => (s.kind === "text" ? s.text : s.kind))).toEqual([
      "Let me check.",
      "tool",
      "It is 1.",
    ]);
    expect(run.steps[1]).toMatchObject({ status: "succeeded", output: "1", latency: 2 });
    expect(run.error).toBeUndefined();
  });

  it("shows the stored output when the event log has expired", () => {
    const run = play(["run.succeeded", { output: "Hi", error_code: null }]);
    expect(run.steps).toEqual([{ kind: "text", text: "Hi", done: true }]);
  });

  it("keeps partial output and the reason when a run fails", () => {
    const run = play(
      ["text.delta", { text: "Hel" }],
      ["run.failed", { output: null, error_code: "timeout", error_message: "Too slow" }],
    );
    expect(run.steps).toHaveLength(1);
    expect(run.error).toEqual({ code: "timeout", message: "Too slow" });
  });
});
