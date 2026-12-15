import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { sessionsSchema, type Session } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { usePanel } from "../context";

/** SEC-048: the devices the account is signed in on, and ending them. */
export function Sessions({ onSignedOut }: { onSignedOut: () => void }) {
  const { api, t, lang } = usePanel();
  const client = useQueryClient();
  const [notice, setNotice] = useState<string | null>(null);
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: ({ signal }) => api.get("/sessions", sessionsSchema, signal) });
  const revoke = useMutation({
    mutationFn: (session: Session) => api.send(`/sessions/${session.id}/revoke`),
    onSuccess: () => {
      setNotice(t.sessionEnded);
      return client.invalidateQueries({ queryKey: ["sessions"] });
    },
  });
  const revokeAll = useMutation({
    mutationFn: (keepCurrent: boolean) => api.send("/sessions/revoke-all", { keep_current: keepCurrent }),
    onSuccess: (_, keepCurrent) => {
      if (!keepCurrent) {
        onSignedOut();
        return;
      }
      setNotice(t.othersEnded);
      return client.invalidateQueries({ queryKey: ["sessions"] });
    },
  });
  const when = (iso: string) => new Date(iso).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB");

  return (
    <section aria-labelledby="jb-sessions-title">
      <h1 id="jb-sessions-title">{t.sessionsTitle}</h1>
      <p>{t.sessionsIntro}</p>
      <p role="status" className="jb-notice">
        {notice}
      </p>
      <ErrorText error={sessions.error ?? revoke.error ?? revokeAll.error} />
      {sessions.isPending ? <p role="status">{t.loading}</p> : null}
      {sessions.data ? (
        <table className="jb-table">
          <thead>
            <tr>
              <th scope="col">{t.device}</th>
              <th scope="col">{t.started}</th>
              <th scope="col">{t.lastUsed}</th>
              <th scope="col">
                <span className="jb-visually-hidden">{t.endSession}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {sessions.data.items.map((s) => (
              <tr key={s.id}>
                <td>
                  {s.user_agent ?? t.unknownDevice}
                  {s.current ? <span className="jb-badge"> {t.thisDevice}</span> : null}
                </td>
                <td>{when(s.started_at)}</td>
                <td>{when(s.last_used_at)}</td>
                <td>
                  {s.current ? null : (
                    <button type="button" className="jb-secondary" disabled={revoke.isPending} onClick={() => revoke.mutate(s)}>
                      {t.endSession}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      <div className="jb-row">
        <button type="button" className="jb-secondary" disabled={revokeAll.isPending} onClick={() => revokeAll.mutate(true)}>
          {t.endOthers}
        </button>
        <button type="button" className="jb-danger" disabled={revokeAll.isPending} onClick={() => revokeAll.mutate(false)}>
          {t.endAll}
        </button>
      </div>
    </section>
  );
}
