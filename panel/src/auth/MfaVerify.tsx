import { useState, type FormEvent } from "react";
import { recoveryFormSchema, recoveryUsedSchema } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { Field } from "../components/Field";
import { usePanel } from "../context";
import { CodeForm } from "./CodeForm";
import { fieldErrors } from "./formErrors";

export function MfaVerify({ onVerified, onStartOver }: { onVerified: (recoveryLeft: number | null) => void; onStartOver: () => void }) {
  const { api, t } = usePanel();
  const [recovery, setRecovery] = useState(false);
  return (
    <section className="jb-card" aria-labelledby="jb-verify-title">
      <h1 id="jb-verify-title">{t.verifyTitle}</h1>
      {recovery ? (
        <RecoveryForm
          submit={async (code) => {
            const used = await api.post("/auth/mfa/recovery", recoveryUsedSchema, { code });
            onVerified(used.remaining_recovery_codes);
          }}
        />
      ) : (
        <>
          <p>{t.verifyIntro}</p>
          <CodeForm submitLabel={t.verify} submit={async (code) => {
            await api.send("/auth/mfa/totp/verify", { code });
            onVerified(null);
          }} />
        </>
      )}
      <div className="jb-row">
        <button type="button" className="jb-link" onClick={() => setRecovery(!recovery)}>
          {recovery ? t.useTotp : t.useRecovery}
        </button>
        <button type="button" className="jb-link" onClick={onStartOver}>
          {t.startOver}
        </button>
      </div>
    </section>
  );
}

function RecoveryForm({ submit }: { submit: (code: string) => Promise<void> }) {
  const { t } = usePanel();
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const parsed = recoveryFormSchema.safeParse({ code });
    if (!parsed.success) {
      setError(fieldErrors(parsed.error, t).code ?? t.recoveryRequired);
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
        label={t.recoveryCode}
        name="recovery"
        autoComplete="off"
        spellCheck={false}
        value={code}
        onChange={(e) => setCode(e.target.value)}
        error={error}
        required
      />
      <button type="submit" className="jb-primary" disabled={busy} aria-busy={busy}>
        {t.verify}
      </button>
    </form>
  );
}
