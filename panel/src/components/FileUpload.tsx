import { useId, useRef, useState, type FormEvent } from "react";
import type { Messages } from "../i18n";
import { usePanel } from "../context";
import { ErrorText } from "./ErrorText";

// The server's limit (config.upload_max_file_bytes) and types (ING-010); the server checks
// again from the bytes, so these only spare a useless upload.
export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const ACCEPTED = [".pdf", ".docx", ".txt", ".md", ".markdown", ".html", ".htm"];

export function fileProblem(file: File | null, t: Messages, accept: string[] = ACCEPTED, typeMessage: string = t.fileType): string | null {
  if (!file) return t.chooseFile;
  const name = file.name.toLowerCase();
  if (!accept.some((ext) => name.endsWith(ext))) return typeMessage;
  if (file.size > MAX_FILE_BYTES) return t.fileTooLarge;
  return null;
}

/** A file picker with a submit button; `send` does the upload and may throw an ApiError. */
export function FileUpload({
  label,
  button,
  send,
  accept = ACCEPTED,
  typeMessage,
}: {
  label: string;
  button: string;
  send: (file: File) => Promise<void>;
  accept?: string[];
  typeMessage?: string;
}) {
  const { t } = usePanel();
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const found = fileProblem(file, t, accept, typeMessage);
    setProblem(found);
    setFailure(null);
    if (found || !file) return;
    setBusy(true);
    try {
      await send(file);
      setFile(null);
      if (input.current) input.current.value = "";
    } catch (error) {
      setFailure(error);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate>
      <ErrorText error={failure} />
      <div className="jb-field">
        <label htmlFor={id}>{label}</label>
        <input
          ref={input}
          id={id}
          type="file"
          accept={accept.join(",")}
          aria-invalid={problem ? true : undefined}
          aria-describedby={problem ? `${id}-error` : undefined}
          onChange={(e) => {
            setFile(e.target.files?.[0] ?? null);
            setProblem(null);
          }}
        />
        {problem ? (
          <p className="jb-field-error" id={`${id}-error`}>
            {problem}
          </p>
        ) : null}
      </div>
      <button type="submit" className="jb-primary" disabled={busy} aria-busy={busy}>
        {button}
      </button>
    </form>
  );
}
