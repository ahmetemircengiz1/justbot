import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import { CodeForm } from "../auth/CodeForm";
import { usePanel } from "../context";

/** Runs a sensitive action; when the server answers `step_up_required` (SEC-045), asks for a
 * fresh TOTP code in a dialog, then runs the action once more. */
export function useStepUp(): [<T>(action: () => Promise<T>) => Promise<T>, ReactNode] {
  const { api, t } = usePanel();
  const [pending, setPending] = useState<{ resolve: () => void; reject: (e: unknown) => void } | null>(null);

  const run = useCallback(<T,>(action: () => Promise<T>): Promise<T> => {
    return action().catch(async (error: unknown) => {
      if (!(error instanceof ApiError && error.code === "step_up_required")) throw error;
      await new Promise<void>((resolve, reject) => setPending({ resolve, reject }));
      return action();
    });
  }, []);

  const dialog = pending ? (
    <StepUpDialog
      title={t.stepUpTitle}
      onCancel={() => {
        pending.reject(new ApiError(403, "step_up_cancelled"));
        setPending(null);
      }}
    >
      <p>{t.stepUpIntro}</p>
      <CodeForm
        submitLabel={t.verify}
        submit={async (code) => {
          await api.send("/auth/mfa/step-up", { code });
          pending.resolve();
          setPending(null);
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
