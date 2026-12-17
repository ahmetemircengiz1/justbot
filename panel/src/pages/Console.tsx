import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import { botSchema, consoleFormSchema, consoleSchema, type ConsoleAnswer, type Institution } from "../api/schemas";
import { fieldErrors } from "../auth/formErrors";
import { ErrorText } from "../components/ErrorText";
import { TextAreaField } from "../components/Field";
import { usePanel } from "../context";
import type { Route } from "../router";
import { botBase, linkTo } from "./Sources";

type Nav = (route: Route) => void;
// A citation's own address, linked only when it is a web address (string checks: a regex
// literal with two slashes reads as a comment to the rule gate's scan of the built bundle).
function webAddress(url: string | null): url is string {
  const lower = (url ?? "").toLowerCase();
  return lower.startsWith("https:" + "//") || lower.startsWith("http:" + "//");
}

/** Ask a bot from the panel (Spec 05 section 6.1, Bot detail > Test console; Editor+). */
export function Console({ institution, botId, navigate }: { institution: Institution; botId: string; navigate: Nav }) {
  const { api, t } = usePanel();
  const base = botBase(institution.id, botId);
  const bot = useQuery({ queryKey: ["bot", institution.id, botId], queryFn: ({ signal }) => api.get(base, botSchema, signal) });
  const [question, setQuestion] = useState("");
  const [language, setLanguage] = useState<"tr" | "en" | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const result = useRef<HTMLHeadingElement>(null);
  const ask = useMutation({
    mutationFn: (payload: { question: string; language: "tr" | "en" | null }) =>
      api.post(`${base}/console`, consoleSchema, { question: payload.question, ...(payload.language ? { language: payload.language } : {}) }),
  });
  // The answer's heading takes the focus when it arrives, so a screen reader starts there.
  useEffect(() => {
    if (ask.data) result.current?.focus();
  }, [ask.data]);

  if (bot.error instanceof ApiError && bot.error.status === 404) {
    return (
      <section>
        <h1>{t.notFound}</h1>
        {linkTo({ name: "bots", institutionId: institution.id }, navigate, t.backToBots)}
      </section>
    );
  }
  const languages = bot.data?.languages ?? [];
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (ask.isPending) return;
    const parsed = consoleFormSchema.safeParse({ question });
    setErrors(parsed.success ? {} : fieldErrors(parsed.error, t));
    if (!parsed.success) return;
    ask.mutate({ question: parsed.data.question, language: language ?? languages[0] ?? null });
  };
  return (
    <section aria-labelledby="jb-console-title">
      <p>{linkTo({ name: "bot", institutionId: institution.id, botId }, navigate, t.backToBot)}</p>
      <h1 id="jb-console-title">{bot.data ? t.consoleOf(bot.data.name) : t.console}</h1>
      <p>{t.consoleIntro}</p>
      {institution.role === "viewer" ? (
        <p>{t.consoleEditorsOnly}</p>
      ) : (
        <form className="jb-panel-form" onSubmit={submit} noValidate aria-busy={ask.isPending}>
          <ErrorText error={ask.error} />
          <TextAreaField label={t.question} name="question" rows={3} value={question} onChange={(e) => setQuestion(e.target.value)} error={errors.question} />
          {languages.length > 1 ? (
            <div className="jb-field">
              <label htmlFor="jb-console-language">{t.answerLanguage}</label>
              <select id="jb-console-language" aria-describedby="jb-console-language-hint" value={language ?? languages[0]} onChange={(e) => setLanguage(e.target.value as "tr" | "en")}>
                {languages.map((code) => (
                  <option key={code} value={code}>
                    {t.langName[code]}
                  </option>
                ))}
              </select>
              <p id="jb-console-language-hint" className="jb-hint">
                {t.answerLanguageHint}
              </p>
            </div>
          ) : null}
          <button type="submit" className="jb-primary" disabled={ask.isPending}>
            {t.askButton}
          </button>
          <p role="status" className="jb-notice">
            {ask.isPending ? t.asking : null}
          </p>
        </form>
      )}
      {ask.data ? <Result answer={ask.data} institution={institution} botId={botId} navigate={navigate} heading={result} /> : null}
    </section>
  );
}

function Result({
  answer,
  institution,
  botId,
  navigate,
  heading,
}: {
  answer: ConsoleAnswer;
  institution: Institution;
  botId: string;
  navigate: Nav;
  heading: React.RefObject<HTMLHeadingElement | null>;
}) {
  const { t } = usePanel();
  const trace = answer.trace;
  const number = (value: number | null, digits: number) => (value === null ? t.notApplicable : value.toFixed(digits));
  return (
    <div className="jb-console-result">
      <section className="jb-panel-form jb-wide" aria-labelledby="jb-answer-title">
        <h2 id="jb-answer-title" ref={heading} tabIndex={-1}>
          {answer.refused ? t.refusedTitle(answer.reason ?? "-") : t.answerTitle}
        </h2>
        {answer.pii_masked ? <p className="jb-warning">{t.piiMasked}</p> : null}
        {/* The model's text as plain text: nothing in it becomes markup or a link here. */}
        <div className="jb-answer">{answer.answer}</div>
        {answer.refusal ? (
          <>
            {answer.refusal.contact_info ? (
              <p>
                <strong>{answer.refusal.contact_heading}</strong> {answer.refusal.contact_info}
              </p>
            ) : null}
            {answer.refusal.suggestions.length > 0 ? (
              <>
                <h3>{answer.refusal.suggestions_heading}</h3>
                <ul>
                  {answer.refusal.suggestions.map((s, i) => (
                    <li key={`${s.title}-${i}`}>
                      {s.title}
                      {s.excerpt ? <span className="jb-hint"> · {s.excerpt}</span> : null}
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
          </>
        ) : null}
        <h3>{t.citationsTitle}</h3>
        {answer.citations.length === 0 ? (
          <p>{t.noCitations}</p>
        ) : (
          <ol className="jb-citations">
            {answer.citations.map((c) => (
              <li key={c.n}>
                <strong>{webAddress(c.url) ? <a href={c.url} rel="noopener noreferrer nofollow" target="_blank">{c.title}</a> : c.title}</strong>
                {c.article_no ? ` · ${c.article_no}` : null}
                {c.page !== null ? ` · ${t.citationPage(c.page)}` : null}
                {c.date ? ` · ${c.date}` : null}
                {c.snippet ? <p className="jb-hint">{c.snippet}</p> : null}
              </li>
            ))}
          </ol>
        )}
      </section>
      <section className="jb-panel-form jb-wide" aria-labelledby="jb-trace-title">
        <h2 id="jb-trace-title">{t.traceTitle}</h2>
        <dl className="jb-quality">
          <dt>{t.usedLanguage}</dt>
          <dd>{answer.language === "tr" || answer.language === "en" ? t.langName[answer.language] : answer.language}</dd>
          <dt>{t.pipeline}</dt>
          <dd>{trace.pipeline}</dd>
          <dt>{t.queryClass}</dt>
          <dd>{trace.query_class ?? t.notApplicable}</dd>
          <dt>{t.cacheHit}</dt>
          <dd>{trace.cache_hit ? t.cacheYes : t.cacheNo}</dd>
          <dt>{t.model}</dt>
          <dd>{trace.model_id ?? t.notApplicable}</dd>
          <dt>{t.promptVersion}</dt>
          <dd>{trace.prompt_version ?? t.notApplicable}</dd>
          <dt>{t.tokens}</dt>
          <dd>
            {trace.tokens_in} / {trace.tokens_out}
          </dd>
          <dt>{t.firstToken}</dt>
          <dd>{trace.ttft_ms === null ? t.notApplicable : t.ms(trace.ttft_ms)}</dd>
          <dt>{t.totalTime}</dt>
          <dd>{t.ms(trace.total_ms)}</dd>
        </dl>
        <h3>{t.timingsTitle}</h3>
        <div className="jb-scroll">
          <table className="jb-table">
            <thead>
              <tr>
                <th scope="col">{t.stage}</th>
                <th scope="col">{t.duration}</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(trace.timings_ms).map(([stage, ms]) => (
                <tr key={stage}>
                  <td>{stage}</td>
                  <td>
                    {t.ms(ms)}
                    {trace.over_budget.includes(stage) ? <strong className="jb-error-text"> · {t.overBudget}</strong> : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <h3>{t.flagsTitle}</h3>
        {trace.flags.length === 0 ? <p>{t.noFlags}</p> : <p className="jb-flags-list">{trace.flags.join(", ")}</p>}
        <h3>{t.passagesTitle}</h3>
        {trace.passages.length === 0 ? (
          <p>{t.noPassages}</p>
        ) : (
          <div className="jb-scroll">
            <table className="jb-table">
              <thead>
                <tr>
                  <th scope="col">{t.passage}</th>
                  <th scope="col">{t.document}</th>
                  <th scope="col">{t.fusionScore}</th>
                  <th scope="col">{t.similarity}</th>
                  <th scope="col">{t.rerankScore}</th>
                </tr>
              </thead>
              <tbody>
                {trace.passages.map((p, i) => (
                  <tr key={`${p.document_id ?? "x"}-${p.ordinal ?? i}-${i}`}>
                    <td>{t.passageNo(i + 1)}</td>
                    <td>
                      {p.document_id && p.document_title
                        ? linkTo({ name: "document", institutionId: institution.id, botId, documentId: p.document_id }, navigate, `${p.document_title} · ${t.passageNo(p.ordinal ?? 0)}`)
                        : t.unknownPassage}
                    </td>
                    <td>{number(p.score, 4)}</td>
                    <td>{number(p.similarity, 3)}</td>
                    <td>{number(p.rerank_score, 3)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
