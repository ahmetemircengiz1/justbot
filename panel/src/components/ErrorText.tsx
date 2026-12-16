import { ApiError } from "../api/client";
import { usePanel } from "../context";

/** One sentence for a failed call: the server's localized title when it gave one, otherwise the
 * panel's own words. Never the raw error (it may carry internals). */
export function errorMessage(error: unknown, t: ReturnType<typeof usePanel>["t"]): string {
  if (error instanceof ApiError) {
    if (error.code === "network_error") return t.networkError;
    const base = error.title ?? t.unexpectedError;
    return error.retryAfter !== null && error.status === 429 ? `${base} ${t.retryAfter(error.retryAfter)}` : base;
  }
  return t.unexpectedError;
}

export function ErrorText({ error, id }: { error: unknown; id?: string }) {
  const { t } = usePanel();
  if (!error) return null;
  return (
    <p className="jb-error" role="alert" id={id}>
      {errorMessage(error, t)}
    </p>
  );
}
