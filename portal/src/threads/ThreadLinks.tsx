import { Link } from "@tanstack/react-router";
import type { ThreadItem } from "../api/pending";
import { t } from "../i18n";
import { Avatars } from "../shell/people";
import { clock } from "../time";

/** Threads as short rows, on a page that is about something else. */
export function ThreadLinks({ threads }: { threads: ThreadItem[] }) {
  return (
    <ul className="list">
      {threads.map((th) => (
        <li key={th.id}>
          <Link className="li" to="/threads/$id" params={{ id: th.id }} viewTransition>
            <div>
              <b>{th.text ?? t("threads.untitled")}</b>
              <div className="small">
                {th.next_delivery_at ? <span className="will-t">{t("room.nextAt", { time: clock(th.next_delivery_at) })}</span> : <span className="soft">{t("threads.keptInMind")}</span>}
              </div>
            </div>
            <Avatars people={th.people} />
          </Link>
        </li>
      ))}
    </ul>
  );
}
