import { describe, expect, it } from "vitest";

import { parseEvents, type ServerEvent } from "@/lib/sse";

async function parse(chunks: Uint8Array[]): Promise<ServerEvent[]> {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      chunks.forEach((chunk) => controller.enqueue(chunk));
      controller.close();
    },
  });
  const events: ServerEvent[] = [];
  for await (const event of parseEvents(stream)) events.push(event);
  return events;
}

const encode = (text: string) => new TextEncoder().encode(text);

describe("parseEvents", () => {
  const source = 'id: 1-0\r\nevent: text.delta\r\ndata: {"text":"héllo 🔥"}\r\n\r\n: ping\r\n\r\ndata: a\r\ndata: b\r\n\r\n';
  const expected = [
    { id: "1-0", type: "text.delta", data: '{"text":"héllo 🔥"}' },
    { id: undefined, type: "message", data: "a\nb" },
  ];

  it("parses events, comments and multi-line data", async () => {
    expect(await parse([encode(source)])).toEqual(expected);
  });

  it("gives the same result when every byte arrives separately", async () => {
    const bytes = [...encode(source)].map((byte) => Uint8Array.of(byte));
    expect(await parse(bytes)).toEqual(expected);
  });

  it("does not emit an event that was cut off", async () => {
    expect(await parse([encode("data: complete\n\ndata: partial")])).toHaveLength(1);
  });
});
