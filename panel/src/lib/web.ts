/** Only an http(s) address becomes a link: a stored `javascript:` or `data:` never does. */
export function webAddress(url: string | null): url is string {
  const lower = (url ?? "").toLowerCase();
  // Built from parts: a regex or string literal holding two slashes reads as a comment to the rule gate.
  return lower.startsWith("https:" + "//") || lower.startsWith("http:" + "//");
}
