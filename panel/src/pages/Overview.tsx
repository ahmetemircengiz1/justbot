import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { dashboardSchema, usageSchema, type Dashboard, type Institution, type Usage } from "../api/schemas";
import { ErrorText } from "../components/ErrorText";
import { usePanel } from "../context";
import { bars, dollars, percent, share } from "../lib/dashboard";

type Days = 7 | 30;
// The days the window was last switched to, per institution: coming back keeps it.
const rememberedDays = new Map<string, Days>();

/** Forget the remembered window (sign-out, tests). */
export function forgetDashboardWindow(): void {
  rememberedDays.clear();
}

/** The institution's home: role, status and the dashboard of the last 7 or 30 days
 * (Spec 05 section 6.1; every member). */
export function Overview({ institution }: { institution: Institution }) {
  const { api, t } = usePanel();
  const [days, setDaysState] = useState<Days>(() => rememberedDays.get(institution.id) ?? 7);
  const setDays = (next: Days) => {
    rememberedDays.set(institution.id, next);
    setDaysState(next);
  };
  const summary = useQuery({
    queryKey: ["dashboard", institution.id, days],
    queryFn: ({ signal }) => api.get(`/institutions/${institution.id}/dashboard?days=${days}`, dashboardSchema, signal),
  });
  const name = useId();

  return (
    <section aria-labelledby="jb-overview-title">
      <h1 id="jb-overview-title">{institution.name}</h1>
      <dl className="jb-facts">
        <dt>{t.yourRole}</dt>
        <dd>{t.role[institution.role]}</dd>
        <dt>{t.institutionStatus}</dt>
        <dd>{t.status[institution.status]}</dd>
      </dl>
      <h2 className="jb-dash-title">{t.dashboard}</h2>
      <fieldset className="jb-filters">
        <legend>{t.dashboardWindow}</legend>
        {([7, 30] as const).map((n) => (
          <label key={n} className="jb-choice">
            <input type="radio" name={name} value={n} checked={days === n} onChange={() => setDays(n)} />
            {t.lastDays(n)}
          </label>
        ))}
      </fieldset>
      {summary.isPending && <p role="status">{t.loading}</p>}
      {summary.isError && <ErrorText error={summary.error} />}
      {summary.data && <DashboardView data={summary.data} />}
      <UsageSection institution={institution} days={days} />
    </section>
  );
}

function DashboardView({ data }: { data: Dashboard }) {
  const { t, lang } = usePanel();
  const locale = lang === "tr" ? "tr-TR" : "en-GB";
  const number = (n: number) => new Intl.NumberFormat(locale).format(n);
  const decided = data.answered + data.refused;
  const tiles: [string, string, (string | undefined)?][] = [
    [t.dashQuestions, number(data.questions)],
    [t.dashAnswered, percent(share(data.answered, decided), locale), t.dashOfDecided(number(decided))],
    [t.dashRefused, percent(share(data.refused, decided), locale), notCounted(data, number, t)],
    [t.dashThumbsUp, percent(share(data.thumbs_up, data.thumbs_up + data.thumbs_down), locale), t.dashRatings(number(data.thumbs_up + data.thumbs_down))],
    [t.dashCacheHits, percent(share(data.cache_hits, data.traced), locale)],
    [t.dashTokens, number(data.tokens_in + data.tokens_out), t.dashTokensSplit(number(data.tokens_in), number(data.tokens_out))],
    data.cost_micro_usd === null ? [t.dashCost, "–", t.dashNoPrice] : [t.dashCost, dollars(data.cost_micro_usd, locale), t.dashCostNote],
  ];
  return (
    <>
      <p className="jb-hint">{t.dashSpan(day(data.first_day, locale), day(data.last_day, locale))}</p>
      <dl className="jb-tiles">
        {tiles.map(([label, value, note]) => (
          <div key={label} className="jb-tile">
            <dt>{label}</dt>
            <dd className="jb-tile-value">{value}</dd>
            {note && <dd className="jb-hint">{note}</dd>}
          </div>
        ))}
      </dl>
      <Budget data={data} locale={locale} />
      <DailyChart data={data} locale={locale} />
      <h3>{t.dashTopDocuments}</h3>
      <p className="jb-hint">{t.dashTopDocumentsNote}</p>
      {data.top_documents.length === 0 ? (
        <p>{t.dashNoCitations}</p>
      ) : (
        <table className="jb-table">
          <thead>
            <tr>
              <th scope="col">{t.dashDocument}</th>
              <th scope="col">{t.dashBot}</th>
              <th scope="col">{t.dashCitedAnswers}</th>
            </tr>
          </thead>
          <tbody>
            {data.top_documents.map((doc) => (
              <tr key={`${doc.bot_id} ${doc.title}`}>
                <td>{doc.title}</td>
                <td>{doc.bot_name}</td>
                <td>{number(doc.answers)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

type Figures = Usage["totals"];

/** Usage and cost per bot (OPS-080, OPS-081), as the worker last computed it. */
function UsageSection({ institution, days }: { institution: Institution; days: Days }) {
  const { api, t, lang } = usePanel();
  const locale = lang === "tr" ? "tr-TR" : "en-GB";
  const usage = useQuery({
    queryKey: ["usage", institution.id, days],
    queryFn: ({ signal }) => api.get(`/institutions/${institution.id}/usage?days=${days}`, usageSchema, signal),
  });
  const number = (n: number) => new Intl.NumberFormat(locale).format(n);
  const money = (micro: number | null) => (micro === null ? "–" : dollars(micro, locale));
  const cells = (f: Figures) => [
    number(f.questions),
    percent(share(f.cache_hits, f.answered + f.refused), locale),
    percent(share(f.refused_without_llm, f.answered + f.refused), locale),
    number(f.tokens_in + f.tokens_out),
    money(f.cost_micro_usd),
    money(f.cost_per_question_micro_usd),
  ];
  const heads = [t.usageQuestions, t.usageCacheHits, t.usageNoLlm, t.usageTokens, t.usageCost, t.usagePerQuestion];
  return (
    <>
      <h3>{t.usageTitle}</h3>
      <p className="jb-hint">{t.usageNote}</p>
      {usage.isPending && <p role="status">{t.loading}</p>}
      {usage.isError && <ErrorText error={usage.error} />}
      {usage.data &&
        (usage.data.computed_at === null ? (
          <p>{t.usageNotYet}</p>
        ) : (
          <>
            <p className="jb-hint">
              {t.usageComputedAt(new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(usage.data.computed_at)))}
            </p>
            <table className="jb-table">
              <thead>
                <tr>
                  <th scope="col">{t.usageBot}</th>
                  {heads.map((h) => (
                    <th key={h} scope="col">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {usage.data.bots.map((bot, i) => (
                  <tr key={bot.bot_id ?? `deleted-${i}`}>
                    <th scope="row">{bot.bot_name ?? t.usageDeletedBot}</th>
                    {cells(bot).map((c, j) => (
                      <td key={heads[j]}>{c}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr>
                  <th scope="row">{t.usageTotal}</th>
                  {cells(usage.data.totals).map((c, j) => (
                    <td key={heads[j]}>{c}</td>
                  ))}
                </tr>
              </tfoot>
            </table>
          </>
        ))}
    </>
  );
}

/** The answers outside the shares: cut short, or search results only (budget used up). */
function notCounted(data: Dashboard, number: (n: number) => string, t: ReturnType<typeof usePanel>["t"]): string | undefined {
  const parts = [
    data.interrupted > 0 ? t.dashInterrupted(number(data.interrupted)) : null,
    data.search_only > 0 ? t.dashSearchOnly(number(data.search_only)) : null,
  ].filter((p): p is string => p !== null);
  return parts.length > 0 ? parts.join("; ") : undefined;
}

function Budget({ data, locale }: { data: Dashboard; locale: string }) {
  const { t } = usePanel();
  const id = useId();
  const number = (n: number) => new Intl.NumberFormat(locale).format(n);
  if (data.budget === null) {
    return (
      <>
        <h3>{t.dashBudget}</h3>
        <p>{t.dashBudgetUnavailable}</p>
      </>
    );
  }
  const { used, reserved, limit, period } = data.budget;
  // The gate refuses by what is booked (billed plus calls in flight), so "used up" follows it.
  const full = limit > 0 && Math.max(used, reserved) >= limit;
  return (
    <>
      <h3 id={id}>{t.dashBudget}</h3>
      <div className="jb-meter">
        <meter aria-labelledby={id} min={0} max={Math.max(limit, 1)} value={Math.min(used, limit)} />
        <p>
          {t.dashBudgetUse(number(used), number(limit), percent(share(used, limit), locale), period)}
          {reserved > used && <> {t.dashBudgetReserved(number(reserved))}</>}
          {full && <strong> {t.dashBudgetFull}</strong>}
        </p>
      </div>
    </>
  );
}

const WIDTH = 600;
const HEIGHT = 160;

function DailyChart({ data, locale }: { data: Dashboard; locale: string }) {
  const { t } = usePanel();
  const [hover, setHover] = useState<number | null>(null);
  const caption = useId();
  const geometry = bars(
    data.daily.map((d) => d.questions),
    WIDTH,
    HEIGHT,
  );
  const top = Math.max(0, ...data.daily.map((d) => d.questions));
  const slot = WIDTH / Math.max(1, data.daily.length);
  const shown = hover === null ? null : data.daily[hover];
  return (
    <figure className="jb-chart">
      <figcaption id={caption}>
        <h3>{t.dashDaily}</h3>
      </figcaption>
      <div className="jb-chart-plot">
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT + 1}`} role="img" aria-labelledby={caption} aria-describedby={`${caption}-sum`} preserveAspectRatio="none" onMouseLeave={() => setHover(null)}>
          <line x1={0} x2={WIDTH} y1={HEIGHT + 0.5} y2={HEIGHT + 0.5} className="jb-chart-axis" />
          {geometry.map((bar, i) => (
            <g key={data.daily[i]?.day ?? i}>
              {bar.height > 0 && <path d={roundedTop(bar)} className={hover === i ? "jb-bar jb-bar-active" : "jb-bar"} />}
              <rect x={i * slot} y={0} width={slot} height={HEIGHT} fill="transparent" onMouseEnter={() => setHover(i)} />
            </g>
          ))}
        </svg>
        {shown && hover !== null && (
          <div className="jb-tooltip" style={{ left: `${((hover + 0.5) / data.daily.length) * 100}%` }} aria-hidden="true">
            <strong>{day(shown.day, locale)}</strong>
            <br />
            {t.dashDayLine(shown.questions, shown.answered, shown.refused)}
          </div>
        )}
        <div className="jb-chart-ticks" aria-hidden="true">
          <span>{day(data.first_day, locale)}</span>
          <span>{day(data.last_day, locale)}</span>
        </div>
      </div>
      <p id={`${caption}-sum`} className="jb-hint">
        {t.dashDailySummary(top, day(data.first_day, locale), day(data.last_day, locale))}
      </p>
      <details>
        <summary>{t.dashAsTable}</summary>
        <table className="jb-table">
          <thead>
            <tr>
              <th scope="col">{t.dashDay}</th>
              <th scope="col">{t.dashQuestions}</th>
              <th scope="col">{t.dashAnsweredCount}</th>
              <th scope="col">{t.dashRefusedCount}</th>
            </tr>
          </thead>
          <tbody>
            {data.daily.map((d) => (
              <tr key={d.day}>
                <th scope="row">{day(d.day, locale)}</th>
                <td>{d.questions}</td>
                <td>{d.answered}</td>
                <td>{d.refused}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

/** A bar with 4px rounded top corners, flat on the baseline. */
function roundedTop(bar: { x: number; y: number; width: number; height: number }): string {
  const r = Math.min(4, bar.width / 2, bar.height);
  const { x, y, width: w, height: h } = bar;
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

/** A calendar day (YYYY-MM-DD, already local to the institution) as a short date. */
function day(iso: string, locale: string): string {
  const parsed = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleDateString(locale, { day: "numeric", month: "short", timeZone: "UTC" });
}
