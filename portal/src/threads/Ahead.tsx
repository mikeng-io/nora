import { Link } from "@tanstack/react-router";
import type { ThreadItem } from "../api/client";
import { startOf } from "../circle/moment";
import { t } from "../i18n";
import { useNow } from "../now";
import { Avatars } from "../shell/people";
import { dayLabel, hourMinute } from "../time";
import { stepsAhead } from "./data";

/** Everything Nora will do next, across every thread, as knots on one line. */
export function Ahead({ threads }: { threads: ThreadItem[] }) {
  const steps = stepsAhead(threads, useNow());
  if (!steps.length) return null;
  const day = (ms: number) => new Date(ms).setHours(0, 0, 0, 0);
  return (
    <section className="next-up">
      <h2>{t("ahead.title")}</h2>
      <ol className="steps" tabIndex={0} aria-label={t("ahead.title")}>
        {steps.map((s, i) => {
          const first = !i || day(steps[i - 1]!.ms) !== day(s.ms);
          return (
            <li key={s.thread.id + s.id} className={first ? "first" : undefined}>
              <span className="when-day">{first ? (day(s.ms) === startOf(0) ? t("circle.today") : dayLabel(s.ms)) : ""}</span>
              <Link to="/threads/$id" params={{ id: s.thread.id }} viewTransition>
                <span className="will-t mono">{hourMinute(s.ms)}</span>
                <span className="what">{s.text ?? t("threads.nextStep")}</span>
                <Avatars people={s.thread.people.slice(0, 4)} />
              </Link>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
