import { useQueries } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { ThreadItem } from "../api/pending";
import { q } from "../api/queries";
import { startOf } from "../circle/moment";
import { t } from "../i18n";
import { nowMs } from "../now";
import { Avatars } from "../shell/people";
import { dayLabel, hourMinute } from "../time";

/** Everything Nora will do next, across every thread, as knots on one line. */
export function Ahead({ threads }: { threads: ThreadItem[] }) {
  const extras = useQueries({ queries: threads.map((th) => q.threadExtra(th.id)) });
  const steps = extras
    .flatMap((e, i) => (e.data?.payload?.ahead ?? []).map((s) => ({ ...s, thread: threads[i]!, ms: Date.parse(s.at) })))
    .filter((s) => s.ms > nowMs())
    .sort((a, b) => a.ms - b.ms);
  if (!steps.length) return null;
  const day = (ms: number) => new Date(ms).setHours(0, 0, 0, 0);
  return (
    <section className="next-up">
      <h2>{t("ahead.title")}</h2>
      <ol className="steps" tabIndex={0} aria-label={t("ahead.title")}>
        {steps.map((s, i) => {
          const first = !i || day(steps[i - 1]!.ms) !== day(s.ms);
          return (
            <li key={s.thread.id + s.at} className={first ? "first" : undefined}>
              <span className="when-day">{first ? (day(s.ms) === startOf(0) ? t("circle.today") : dayLabel(s.ms)) : ""}</span>
              <Link to="/threads/$id" params={{ id: s.thread.id }} viewTransition>
                <span className="will-t mono">{hourMinute(s.ms)}</span>
                <span className="what">{s.text}</span>
                <Avatars people={s.thread.people.slice(0, 4)} />
              </Link>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
