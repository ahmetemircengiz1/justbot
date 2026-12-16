import { useEffect, useRef } from "react";
import { renderNote } from "../lib/safeHtml";

/** The note as the reader will see it: nodes from lib/safeHtml, never an HTML string. */
export function NotePreview({ markdown, label }: { markdown: string; label: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (el) el.replaceChildren(renderNote(el.ownerDocument, markdown));
  }, [markdown]);
  return <div ref={ref} className="jb-note-preview" role="region" aria-label={label} />;
}
