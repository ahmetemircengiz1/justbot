import { useEffect, useRef, useState } from "react";
import { enrollmentSchema, recoveryCodesSchema } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { usePanel } from "../context";
import { CodeForm } from "./CodeForm";

type Enrollment = { secret: string; otpauth_uri: string };

/** First sign-in: TOTP is mandatory before the panel opens (SEC-044). The secret is shown once,
 * then the recovery codes once; neither is kept in the page after it moves on. */
export function MfaEnroll({ onDone, onStartOver }: { onDone: () => void; onStartOver: () => void }) {
  const { api, t } = usePanel();
  const [enrollment, setEnrollment] = useState<Enrollment | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return; // one setup per screen (StrictMode runs effects twice in dev)
    started.current = true;
    api.post("/auth/mfa/totp/setup", enrollmentSchema).then(setEnrollment, setFailure);
  }, [api]);

  if (codes) {
    return (
      <section className="jb-card" aria-labelledby="jb-recovery-title">
        <h1 id="jb-recovery-title">{t.recoveryTitle}</h1>
        <p>{t.recoveryIntro}</p>
        <ul className="jb-codes">
          {codes.map((code) => (
            <li key={code}>
              <code>{code}</code>
            </li>
          ))}
        </ul>
        <label className="jb-check">
          <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
          {t.recoverySaved}
        </label>
        <button type="button" className="jb-primary" disabled={!saved} onClick={onDone}>
          {t.continue}
        </button>
      </section>
    );
  }

  return (
    <section className="jb-card" aria-labelledby="jb-enroll-title">
      <h1 id="jb-enroll-title">{t.enrollTitle}</h1>
      <p>{t.enrollIntro}</p>
      <ErrorText error={failure} />
      {enrollment ? (
        <>
          <p>{t.enrollStep1}</p>
          <p>
            <span className="jb-label">{t.secretKey}: </span>
            <code className="jb-secret">{groups(enrollment.secret)}</code>
          </p>
          <p className="jb-hint">
            {t.enrollUri} <code className="jb-uri">{enrollment.otpauth_uri}</code>
          </p>
          <p>{t.enrollStep2}</p>
          <CodeForm
            submitLabel={t.verify}
            submit={async (code) => {
              const result = await api.post("/auth/mfa/totp/confirm", recoveryCodesSchema, { code });
              setEnrollment(null);
              setCodes(result.recovery_codes);
            }}
          />
        </>
      ) : failure ? null : (
        <p role="status">{t.loading}</p>
      )}
      <div className="jb-row">
        <button type="button" className="jb-link" onClick={onStartOver}>
          {t.startOver}
        </button>
      </div>
    </section>
  );
}

/** "ABCD EFGH …": easier to type into a phone. */
export function groups(secret: string): string {
  return secret.replace(/(.{4})/g, "$1 ").trim();
}
