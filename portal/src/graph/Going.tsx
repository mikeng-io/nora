// What goes on, by name: the way into the picture, and what there is to read while it is still being drawn.
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import type { ThreadItem } from "../api/client";
import { tn, t } from "../i18n";
import { useNow } from "../now";
import { Waiting } from "../shell/states";
import { threadName } from "../threads/called";
import { listedThreads, stepsOf, useThreads } from "../threads/data";
import { threadTime } from "../threads/when";
import { age, clock } from "../time";

const FEW = 4;

/** The matters that go on in every group of theirs: `known` once all are read, `null` when they cannot be or only a part of them came, and until then what another page had read. */
export function useMatters(): { shown: ThreadItem[]; known: ThreadItem[] | null | undefined } {
  const { items, all, error, partly } = useThreads(), client = useQueryClient();
  const early = useMemo(() => listedThreads(client), [client]);
  return { shown: all || items.length ? items : early, known: all && !partly ? items : error || partly ? null : undefined };
}

/** When a matter is, or how long ago something came of it. */
export function useMatterTime() {
  const now = useNow();
  return (th: ThreadItem) => {
    const at = stepsOf(th, now)[0]?.at;
    return at ? { will: true, text: t("room.nextAt", { time: clock(at) }) } : { will: false, text: threadTime(th, now) ?? age(th.changed_at) };
  };
}

/** The first few of them. One under a hand is `lit` in the picture, and one that is lit there stands out here. */
export function Going({ matters, waits, lit, light, open }: { matters: ThreadItem[]; waits: boolean; lit: string | undefined; light: (anchor: string | null) => void; open: (anchor: string) => void }) {
  const when = useMatterTime();
  if (!matters.length) return waits ? <div className="ggoing"><Waiting what={t("read.threads")} like="line" many={FEW} /></div> : null;
  return (
    <nav className="ggoing" aria-label={t("graph.going")} onPointerLeave={() => light(null)}>
      <ul>
        {matters.slice(0, FEW).map((th) => {
          const { will, text } = when(th);
          return (
            <li key={th.id}>
              <button data-lit={lit === th.anchor || undefined} data-will={will || undefined} onPointerEnter={(e) => e.pointerType !== "touch" && light(th.anchor)} onFocus={(e) => e.currentTarget.matches(":focus-visible") && light(th.anchor)} onBlur={() => light(null)} onClick={() => open(th.anchor)}>
                <i aria-hidden="true" /><b>{threadName(th)}</b><span className={will ? "will-t" : "soft"}>{text}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {matters.length > FEW && <Link className="small soft" to="/" viewTransition>{tn("graph.allGoing", matters.length)}</Link>}
    </nav>
  );
}
