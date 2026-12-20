// What the publish gate's result allows, and how its codes read.
import type { GateRun, GateStatus } from "../api/gate";

export type PublishMode = "publish" | "override" | "blocked" | "needs_gate";

/** What an owner may do now (EVL-052); the server decides again on every publish. */
export function publishMode(governing: GateRun | null): PublishMode {
  if (governing?.state === "passed") return "publish";
  if (governing?.state === "overridable") return "override";
  if (governing?.state === "failed") return "blocked";
  return "needs_gate";
}

export function inProgress(run: GateRun | null): boolean {
  return run?.state === "queued" || run?.state === "running";
}

/** The result to show: the one a publish goes through, else the newest if it finished. */
export function shownResult(status: GateStatus): GateRun | null {
  if (status.governing) return status.governing;
  return status.run && publishMode(status.run) !== "needs_gate" ? status.run : null;
}

/** A new run only where the server would start one: it hands a fresh pass or a security failure
 * back (EVL-053, EVL-052), and a run in progress too. */
export function canStart(status: GateStatus): boolean {
  const mode = publishMode(status.governing);
  return !inProgress(status.run) && (mode === "needs_gate" || mode === "override");
}

/** A code in the panel's words; an unknown one as it is (own keys only: "constructor" is none). */
export function label(words: Readonly<Record<string, string>>, code: string): string {
  return Object.hasOwn(words, code) ? (words[code] ?? code) : code;
}
