import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { newBotFormSchema, widgetKeySchema, widgetsSchema, type Institution } from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field } from "../components/Field";
import { usePanel } from "../context";
import type { Route } from "../router";
import { linkTo } from "./Sources";

// An institution's widgets fit one page (the server's page limit).
const PAGE = 100;

export function widgetsPath(institutionId: string): string {
  return `/institutions/${institutionId}/widgets`;
}

/** Where a key just made is kept until its widget's page shows it: in memory only, read once. */
export function freshKeyQuery(institutionId: string, widgetId: string) {
  return ["widget-fresh-key", institutionId, widgetId] as const;
}

/** The widget list (Spec 05 section 6.1) and, for owners and editors, a new widget by name. */
export function Widgets({ institution, navigate }: { institution: Institution; navigate: (route: Route) => void }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const widgets = useQuery({
    queryKey: ["widgets", institution.id],
    queryFn: ({ signal }) => api.get(`${widgetsPath(institution.id)}?limit=${PAGE}`, widgetsSchema, signal),
  });
  const canEdit = institution.role !== "viewer"; // a hint only: the server decides (API-060)
  const [name, setName] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const create = useMutation({
    mutationFn: (body: { name: string }) => api.post(widgetsPath(institution.id), widgetKeySchema, body),
    onSuccess: async (created) => {
      // The plain key exists only in this answer (SEC-090): its page shows it once.
      client.setQueryData(freshKeyQuery(institution.id, created.widget.id), created.key);
      await client.invalidateQueries({ queryKey: ["widgets", institution.id] });
      navigate({ name: "widget", institutionId: institution.id, widgetId: created.widget.id });
    },
  });
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (create.isPending) return;
    const parsed = newBotFormSchema.safeParse({ name });
    setErrors(parsed.success ? {} : fieldErrors(parsed.error, t));
    if (parsed.success) create.mutate(parsed.data);
  };
  return (
    <section aria-labelledby="jb-widgets-title">
      <h1 id="jb-widgets-title">{t.widgets}</h1>
      <p>{t.widgetsIntro}</p>
      <ErrorText error={widgets.error} />
      {widgets.isPending ? <p role="status">{t.loading}</p> : null}
      {widgets.data && widgets.data.items.length === 0 ? <p>{t.noWidgets}</p> : null}
      {widgets.data && widgets.data.items.length > 0 ? (
        <div className="jb-scroll">
          <table className="jb-table">
            <thead>
              <tr>
                <th scope="col">{t.name}</th>
                <th scope="col">{t.widgetStatusLabel}</th>
                <th scope="col">{t.widgetBots}</th>
                <th scope="col">{t.keyPrefix}</th>
                <th scope="col">{t.updatedAt}</th>
              </tr>
            </thead>
            <tbody>
              {widgets.data.items.map((widget) => (
                <tr key={widget.id}>
                  <td>{linkTo({ name: "widget", institutionId: institution.id, widgetId: widget.id }, navigate, widget.name)}</td>
                  <td>
                    <span className={`jb-status jb-status-${widget.status}`}>{t.widgetStatus[widget.status]}</span>
                  </td>
                  <td>{t.botCount(widget.bot_ids.length)}</td>
                  <td>
                    <code>{widget.key_prefix}…</code>
                  </td>
                  <td>{when(widget.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {canEdit ? (
        <form className="jb-panel-form" onSubmit={submit} noValidate aria-labelledby="jb-newwidget-title">
          <h2 id="jb-newwidget-title">{t.newWidget}</h2>
          <ErrorText error={create.error} />
          <Field label={t.newWidgetName} name="name" value={name} onChange={(e) => setName(e.target.value)} error={errors.name} required />
          <button type="submit" className="jb-primary" disabled={create.isPending}>
            {t.create}
          </button>
        </form>
      ) : null}
    </section>
  );
}
