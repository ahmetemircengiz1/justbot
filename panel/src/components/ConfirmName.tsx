import { useState } from "react";
import { usePanel } from "../context";
import { Field } from "./Field";

/** A destructive action confirmed by typing the item's name in full (API-061: no browser
 * confirm()). Opened by its button; the action runs only when the name matches. */
export function ConfirmName({
  name,
  prompt,
  action,
  pending,
  onConfirm,
}: {
  name: string;
  prompt: string;
  action: string;
  pending: boolean;
  onConfirm: () => void;
}) {
  const { t } = usePanel();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  if (!open) {
    return (
      <button type="button" className="jb-link" onClick={() => setOpen(true)}>
        {action}
      </button>
    );
  }
  const matches = typed.trim() === name;
  return (
    <form
      className="jb-danger-zone"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (matches && !pending) onConfirm();
      }}
    >
      <p>{prompt}</p>
      <Field label={t.typeNameToConfirm} value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
      <button type="submit" className="jb-danger" disabled={!matches || pending}>
        {action}
      </button>{" "}
      <button
        type="button"
        className="jb-link"
        onClick={() => {
          setOpen(false);
          setTyped("");
        }}
      >
        {t.cancel}
      </button>
    </form>
  );
}
