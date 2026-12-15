import { useState, type FormEvent, type ReactNode } from "react";
import { normalizeCode, totpFormSchema } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { Field } from "../components/Field";
import { usePanel } from "../context";
import { fieldErrors } from "./formErrors";

/** A 6-digit TOTP code form: checked locally, then handed to `submit`. Its failure is shown and
 * the box emptied, so a wrong code is never sent twice by accident. */
export function CodeForm({
  submit,
  submitLabel,
  children,
}: {
  submit: (code: string) => Promise<void>;
  submitLabel: string;
  children?: ReactNode;
}) {
  const { t } = usePanel();
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const parsed = totpFormSchema.safeParse({ code: normalizeCode(code) });
    if (!parsed.success) {
      setError(fieldErrors(parsed.error, t).code ?? t.codeFormat);
      return;
    }
    setError(null);
    setFailure(null);
    setBusy(true);
    try {
      await submit(parsed.data.code);
    } catch (failed) {
      setCode("");
      setFailure(failed);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={onSubmit} noValidate>
      <ErrorText error={failure} />
      <Field
        label={t.code}
        name="code"
        inputMode="numeric"
        autoComplete="one-time-code"
        maxLength={9}
        value={code}
        onChange={(e) => setCode(e.target.value)}
        error={error}
        required
      />
      {children}
      <button type="submit" className="jb-primary" disabled={busy} aria-busy={busy}>
        {submitLabel}
      </button>
    </form>
  );
}
