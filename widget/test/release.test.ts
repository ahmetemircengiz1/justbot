// The widget.js manifest's release logic (#98 review rounds 5, 10 and 12): a pinned version can
// never change, and every entry's `released` follows loader-release.json on every build.
import { describe, expect, it } from "vitest";
import { nextManifest } from "../release.mjs";

const A = "sha384-" + "A".repeat(64);
const B = "sha384-" + "B".repeat(64);
const C = "sha384-" + "C".repeat(64);
const disk = (files: Record<string, string>) => (version: string) => files[version] ?? null;

describe("the loader manifest", () => {
  it("marks the built version released only when it is pinned to exactly that build", () => {
    expect(nextManifest({}, { current: "v1", released: {} }, A, disk({}))).toEqual({
      v1: { file: "v1/widget.js", integrity: A, released: false },
    });
    expect(nextManifest({}, { current: "v1", released: { v1: A } }, A, disk({})).v1!.released).toBe(true);
    expect(() => nextManifest({}, { current: "v1", released: { v1: A } }, B, disk({}))).toThrow(/ship it as a new version/);
  });

  it("works out every older entry's flag again (review round 12)", () => {
    const previous = { v1: { file: "v1/widget.js", integrity: A, released: false } };
    const next = nextManifest(previous, { current: "v2", released: { v1: A } }, B, disk({ v1: A }));
    expect(next).toEqual({
      v1: { file: "v1/widget.js", integrity: A, released: true },
      v2: { file: "v2/widget.js", integrity: B, released: false },
    });
    expect(Object.keys(next)).toEqual(["v1", "v2"]);
    // A flag the manifest claims but the release file does not back is taken away.
    const claimed = { v1: { file: "v1/widget.js", integrity: A, released: true } };
    expect(nextManifest(claimed, { current: "v2", released: {} }, B, disk({ v1: A })).v1!.released).toBe(false);
  });

  it("refuses a pinned version that changed, vanished, or no longer matches its file", () => {
    const previous = { v1: { file: "v1/widget.js", integrity: A } };
    expect(() => nextManifest(previous, { current: "v2", released: { v1: C } }, B, disk({ v1: A }))).toThrow(/v1 is released/);
    expect(() => nextManifest({}, { current: "v2", released: { v1: A } }, B, disk({}))).toThrow(/no longer built or served/);
    expect(() => nextManifest(previous, { current: "v2", released: { v1: A } }, B, disk({ v1: C }))).toThrow(/on disk/);
    expect(() => nextManifest(previous, { current: "v2", released: {} }, B, disk({}))).toThrow(/on disk/);
    expect(() => nextManifest({}, { current: "2", released: {} }, B, disk({}))).toThrow(/current/);
    expect(() => nextManifest({ "../x": { file: "x", integrity: A } }, { current: "v1" }, B, disk({}))).toThrow(/bad version/);
  });

  it("orders versions by number", () => {
    const previous = { v10: { file: "v10/widget.js", integrity: A }, v9: { file: "v9/widget.js", integrity: C } };
    const next = nextManifest(previous, { current: "v2" }, B, disk({ v10: A, v9: C }));
    expect(Object.keys(next)).toEqual(["v2", "v9", "v10"]);
  });
});
