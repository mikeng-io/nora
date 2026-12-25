import { Link } from "@tanstack/react-router";
import type { ThreadItem } from "../api/client";
import { t } from "../i18n";
import { useNow } from "../now";
import { Avatars } from "../shell/people";
import { clock } from "../time";
import { beyond, threadName } from "./called";
import { stepsOf } from "./data";

/** Threads as short rows, on a page that is about something else. */
export function ThreadLinks({ threads }: { threads: ThreadItem[] }) {
  const now = useNow();
  return (
    <ul className="list">
      {threads.map((th) => (
        <li key={th.id}>
          <Link className="li" to="/threads/$id" params={{ id: th.id }} viewTransition>
            <div>
              <b>{threadName(th)}</b>
              <div className="small">
                <Next step={stepsOf(th, now)[0]} thread={th} />
              </div>
            </div>
            <Avatars people={th.people} />
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Next({ step, thread }: { step: ReturnType<typeof stepsOf>[number] | undefined; thread: ThreadItem }) {
  const says = beyond({ summary: thread.summary, text: null }, threadName(thread))[0];
  if (step?.at) return <span className="will-t">{t("room.nextAt", { time: clock(step.at) })}</span>;
  return <span className="soft">{step ? step.text ?? t("threads.nextStep") : says ?? t("threads.keptInMind")}</span>;
}
