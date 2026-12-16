import { useId, type InputHTMLAttributes, type TextareaHTMLAttributes } from "react";

interface FieldProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "id" | "aria-invalid" | "aria-describedby"> {
  label: string;
  error?: string | null | undefined;
  hint?: string | undefined;
}

/** A labelled input whose error is announced and tied to it (WCAG 3.3.1, 1.3.1). */
export function Field({ label, error, hint, ...input }: FieldProps) {
  const id = useId();
  const described = [hint ? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean).join(" ");
  return (
    <div className="jb-field">
      <label htmlFor={id}>{label}</label>
      {hint ? (
        <p className="jb-hint" id={`${id}-hint`}>
          {hint}
        </p>
      ) : null}
      <input id={id} aria-invalid={error ? true : undefined} aria-describedby={described || undefined} {...input} />
      {error ? (
        <p className="jb-field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
    </div>
  );
}

interface TextAreaProps extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "id" | "aria-invalid" | "aria-describedby"> {
  label: string;
  error?: string | null | undefined;
  hint?: string | undefined;
}

/** The multi-line twin of Field. */
export function TextAreaField({ label, error, hint, ...area }: TextAreaProps) {
  const id = useId();
  const described = [hint ? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean).join(" ");
  return (
    <div className="jb-field">
      <label htmlFor={id}>{label}</label>
      {hint ? (
        <p className="jb-hint" id={`${id}-hint`}>
          {hint}
        </p>
      ) : null}
      <textarea id={id} aria-invalid={error ? true : undefined} aria-describedby={described || undefined} {...area} />
      {error ? (
        <p className="jb-field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
