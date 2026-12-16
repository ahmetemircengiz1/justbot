import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { botSchema, botsSchema, newBotFormSchema, type Institution } from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { Field } from "../components/Field";
import { usePanel } from "../context";
import { href, type Route } from "../router";

// An institution has at most 50 bots (decision record 2026-12-10-bot-yonetimi): one page holds them.
const PAGE = 100;

export function botsQuery(api: ReturnType<typeof usePanel>["api"], institutionId: string) {
  return {
    queryKey: ["bots", institutionId],
    queryFn: ({ signal }: { signal: AbortSignal }) => api.get(`/institutions/${institutionId}/bots?limit=${PAGE}`, botsSchema, signal),
  };
}

/** The bot list (Spec 05 section 6.1) and, for owners and editors, a new bot by name. */
export function Bots({ institution, navigate }: { institution: Institution; navigate: (route: Route) => void }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const bots = useQuery(botsQuery(api, institution.id));
  const canEdit = institution.role !== "viewer"; // a hint only: the server decides (API-060)
  const [name, setName] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const create = useMutation({
    mutationFn: (body: { name: string }) => api.post(`/institutions/${institution.id}/bots`, botSchema, body),
    onSuccess: async (bot) => {
      await client.invalidateQueries({ queryKey: ["bots", institution.id] });
      navigate({ name: "bot", institutionId: institution.id, botId: bot.id });
    },
  });
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (create.isPending) return;
    const parsed = newBotFormSchema.safeParse({ name });
    if (!parsed.success) {
      setErrors(fieldErrors(parsed.error, t));
      return;
    }
    setErrors({});
    create.mutate(parsed.data);
  };

  return (
    <section aria-labelledby="jb-bots-title">
      <h1 id="jb-bots-title">{t.bots}</h1>
      <p>{t.botsIntro}</p>
      <ErrorText error={bots.error} />
      {bots.isPending ? <p role="status">{t.loading}</p> : null}
      {bots.data && bots.data.items.length === 0 ? <p>{t.noBots}</p> : null}
      {bots.data && bots.data.items.length > 0 ? (
        <table className="jb-table">
          <thead>
            <tr>
              <th scope="col">{t.name}</th>
              <th scope="col">{t.botStatusLabel}</th>
              <th scope="col">{t.updatedAt}</th>
            </tr>
          </thead>
          <tbody>
            {bots.data.items.map((bot) => {
              const target: Route = { name: "bot", institutionId: institution.id, botId: bot.id };
              return (
                <tr key={bot.id}>
                  <td>
                    <a
                      href={href(target)}
                      onClick={(event) => {
                        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                        event.preventDefault();
                        navigate(target);
                      }}
                    >
                      {bot.name}
                    </a>
                  </td>
                  <td>
                    <span className={`jb-status jb-status-${bot.status}`}>{t.botStatus[bot.status]}</span>
                  </td>
                  <td>{when(bot.updated_at)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : null}
      {canEdit ? (
        <form className="jb-panel-form" onSubmit={submit} noValidate aria-labelledby="jb-newbot-title">
          <h2 id="jb-newbot-title">{t.newBot}</h2>
          <ErrorText error={create.error} />
          <Field label={t.newBotName} name="name" value={name} onChange={(e) => setName(e.target.value)} error={errors.name} maxLength={120} required />
          <button type="submit" className="jb-primary" disabled={create.isPending}>
            {t.create}
          </button>
        </form>
      ) : null}
    </section>
  );
}
