import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { parseEvent } from "../src/api";
import { SseParser } from "../src/sse";

const STREAM = ": keep-alive\n\nevent: meta\ndata: {\"a\":1}\n\nevent: delta\ndata: {\"text\":\"x\\ny\"}\r\n\r\nevent: done\ndata: {}\n\n";

describe("SseParser", () => {
  it("reads events and drops comments", () => {
    const events = new SseParser().feed(STREAM);
    expect(events).toEqual([
      { event: "meta", data: '{"a":1}' },
      { event: "delta", data: '{"text":"x\\ny"}' },
      { event: "done", data: "{}" },
    ]);
  });

  it("gives the same events however the stream is cut", () => {
    const whole = new SseParser().feed(STREAM);
    fc.assert(
      fc.property(fc.uniqueArray(fc.integer({ min: 1, max: STREAM.length - 1 }), { maxLength: 12 }), (cuts) => {
        const parser = new SseParser();
        const points = [0, ...cuts.sort((a, b) => a - b), STREAM.length];
        const got = [];
        for (let i = 0; i + 1 < points.length; i++) got.push(...parser.feed(STREAM.slice(points[i], points[i + 1])));
        expect(got).toEqual(whole);
      }),
    );
  });

  it("never throws on any input", () => {
    fc.assert(
      fc.property(fc.array(fc.string({ maxLength: 40 }), { maxLength: 10 }), (chunks) => {
        const parser = new SseParser();
        for (const chunk of chunks) for (const e of parser.feed(chunk)) parseEvent(e.event, e.data);
      }),
    );
  });
});

describe("parseEvent", () => {
  it("keeps known events with JSON objects only", () => {
    expect(parseEvent("delta", '{"text":"a"}')).toEqual({ name: "delta", data: { text: "a" } });
    expect(parseEvent("script", "{}")).toBeNull();
    expect(parseEvent("delta", "not json")).toBeNull();
    expect(parseEvent("delta", "null")).toBeNull();
    expect(parseEvent("delta", "3")).toBeNull();
  });
});
