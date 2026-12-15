import type { Institution } from "../api/schemas";
import { usePanel } from "../context";

export function Overview({ institution }: { institution: Institution }) {
  const { t } = usePanel();
  return (
    <section aria-labelledby="jb-overview-title">
      <h1 id="jb-overview-title">{institution.name}</h1>
      <dl className="jb-facts">
        <dt>{t.yourRole}</dt>
        <dd>{t.role[institution.role]}</dd>
        <dt>{t.institutionStatus}</dt>
        <dd>{t.status[institution.status]}</dd>
      </dl>
      <p>{t.overviewSoon}</p>
    </section>
  );
}
