import { useState, type FormEvent } from "react";
import { loginFormSchema, loginSchema } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { Field } from "../components/Field";
import { usePanel } from "../context";
import { fieldErrors } from "./formErrors";

export function SignIn({ onSignedIn }: { onSignedIn: (mfa: "verify" | "enroll") => void }) {
  const { api, t } = usePanel();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const parsed = loginFormSchema.safeParse({ email, password });
    if (!parsed.success) {
      setErrors(fieldErrors(parsed.error, t));
      return;
    }
    setErrors({});
    setFailure(null);
    setBusy(true);
    try {
      const result = await api.post("/auth/login", loginSchema, parsed.data);
      setPassword("");
      onSignedIn(result.mfa);
    } catch (error) {
      setPassword("");
      setFailure(error);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="jb-card" onSubmit={submit} noValidate aria-labelledby="jb-signin-title">
      <h1 id="jb-signin-title">{t.signInTitle}</h1>
      <ErrorText error={failure} />
      <Field
        label={t.email}
        type="email"
        name="email"
        autoComplete="username"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        error={errors.email}
        required
      />
      <Field
        label={t.password}
        type="password"
        name="password"
        autoComplete="current-password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        error={errors.password}
        required
      />
      <button type="submit" className="jb-primary" disabled={busy} aria-busy={busy}>
        {t.signIn}
      </button>
    </form>
  );
}
