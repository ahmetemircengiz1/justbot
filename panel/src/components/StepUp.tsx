import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import { CodeForm } from "../auth/CodeForm";
import { usePanel } from "../context";

/** Runs a sensitive action; when the server answers `step_up_required` (SEC-045), asks for a
 * fresh TOTP code in a dialog, then runs the action once more. */
type Waiter = { resolve: () => void; reject: (e: unknown) => void };

export function useStepUp(): [<T>(action: () => Promise<T>) => Promise<T>, ReactNode] {
  const { api, t } = usePanel();
  // Every action waiting for the code: one dialog serves them all, and each is settled exactly
  // once (a confirmed code runs them again; a cancel or leaving the screen ends them).
  const waiters = useRef<Waiter[]>([]);
  const [open, setOpen] = useState(false);

  const settle = useCallback((outcome: "confirmed" | "cancelled") => {
    const all = waiters.current.splice(0);
    for (const w of all) {
      if (outcome === "confirmed") w.resolve();
      else w.reject(new ApiError(403, "step_up_cancelled"));
    }
    setOpen(false);
  }, []);

  useEffect(() => () => {
    for (const w of waiters.current.splice(0)) w.reject(new ApiError(403, "step_up_cancelled"));
  }, []);

  const run = useCallback(<T,>(action: () => Promise<T>): Promise<T> => {
    return action().catch(async (error: unknown) => {
      if (!(error instanceof ApiError && error.code === "step_up_required")) throw error;
      await new Promise<void>((resolve, reject) => {
        waiters.current.push({ resolve, reject });
        setOpen(true);
      });
      return action();
    });
  }, []);

  const dialog = open ? (
    <StepUpDialog title={t.stepUpTitle} onCancel={() => settle("cancelled")}>
      <p>{t.stepUpIntro}</p>
      <CodeForm
        submitLabel={t.verify}
        submit={async (code) => {
          await api.send("/auth/mfa/step-up", { code });
          settle("confirmed");
        }}
      />
    </StepUpDialog>
  ) : null;
  return [run, dialog];
}

function StepUpDialog({ title, onCancel, children }: { title: string; onCancel: () => void; children: ReactNode }) {
  const { t } = usePanel();
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog || dialog.open) return;
    // Modal where the browser can (focus trapped, page inert); a plain open dialog otherwise.
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
  }, []);
  return (
    <dialog
      ref={ref}
      className="jb-dialog"
      aria-labelledby="jb-stepup-title"
      onCancel={(event) => {
        event.preventDefault();
        onCancel();
      }}
    >
      <h2 id="jb-stepup-title">{title}</h2>
      {children}
      <button type="button" className="jb-link" onClick={onCancel}>
        {t.cancel}
      </button>
    </dialog>
  );
}
