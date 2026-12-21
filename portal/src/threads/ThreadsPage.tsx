import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { flushSync } from "react-dom";
import type { ThreadItem } from "../api/pending";
import { q } from "../api/queries";
import { OfferChips } from "../conversation/Conversation";
import { t } from "../i18n";
import { Avatars, useNames } from "../shell/people";
import { clock } from "../time";
import { threadsQuery, titleName, unitsOf, type Unit } from "./data";
import { holdOrder } from "./heldOrder";
import { ReadNotice } from "./ReadNotice";

export function ThreadsPage({ unit: chosen }: { unit?: string }) {
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const unit = units.find((u) => u.id === chosen) ?? units[0];
  return (
    <div className="in">
      <div className="top">
        <div>
          <h1>{t("threads.title")}</h1>
        </div>
        {units.length > 1 && <UnitChoice units={units} current={unit} />}
      </div>
      <ReadNotice error={rooms.error} what={t("read.rooms")} />
      {unit && <UnitThreads key={unit.id} unit={unit} />}
      {rooms.data && units.length === 0 && <p className="soft">{t("threads.noRooms")}</p>}
    </div>
  );
}

function UnitChoice({ units, current }: { units: Unit[]; current: Unit | undefined }) {
  return (
    <nav className="meta" aria-label={t("nav.group")}>
      {units.map((u) => (
        <Link key={u.id} to="/" search={{ unit: u.id }} className="tag" aria-current={u.id === current?.id ? "page" : undefined}>
          {u.rooms.join(", ") || t("threads.ownUnit")}
        </Link>
      ))}
    </nav>
  );
}

function UnitThreads({ unit }: { unit: Unit }) {
  const threads = useInfiniteQuery(threadsQuery(unit.id));
  const byId = useMemo(() => {
    const m = new Map<string, ThreadItem>();
    for (const page of threads.data?.pages ?? []) for (const th of page.payload?.items ?? []) if (!m.has(th.id)) m.set(th.id, th);
    return m;
  }, [threads.data]);
  const incoming = useMemo(() => [...byId.keys()], [byId]);
  const [held, setHeld] = useState<string[] | null>(null);
  const { shown, waiting } = holdOrder(held, incoming);
  const shownKey = shown.join("\n");
  useEffect(() => {
    if (threads.data && (held === null || held.join("\n") !== shownKey)) setHeld(shownKey ? shownKey.split("\n") : []);
  }, [threads.data, held, shownKey]);

  const takeNewOrder = () => {
    const apply = () => flushSync(() => setHeld(incoming));
    if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) document.startViewTransition(apply);
    else apply();
  };

  const items = shown.map((id) => byId.get(id)).filter((th): th is ThreadItem => !!th);
  const soonest = items.map((th) => th.next_delivery_at).filter((d): d is string => !!d).sort()[0];

  return (
    <>
      {threads.data && (
        <p className="soft swap" key={soonest ?? "none"} style={{ marginTop: -20, marginBottom: 24 }}>
          {soonest ? t("threads.actsNext", { time: clock(soonest) }) : t("threads.nothingPlanned")}
        </p>
      )}
      <ReadNotice error={threads.error} what={t("read.threads")} shownAt={threads.data ? threads.dataUpdatedAt : undefined} />
      {waiting && (
        <p className="note" role="status">
          {t("threads.changed")}
          <button className="b sm" onClick={takeNewOrder}>{t("threads.show")}</button>
        </p>
      )}
      {threads.data && items.length === 0 && <p className="soft">{t("threads.none")}</p>}
      <ol className="line">
        {items.map((th) => <ThreadRow key={th.id} thread={th} />)}
      </ol>
      {threads.hasNextPage && (
        <button className="b" style={{ marginTop: 16 }} onClick={() => threads.fetchNextPage()} disabled={threads.isFetchingNextPage}>
          {t("threads.more")}
        </button>
      )}
    </>
  );
}

function ThreadRow({ thread: th }: { thread: ThreadItem }) {
  const extra = useQuery(q.threadExtra(th.id)).data?.payload;
  const names = useNames();
  return (
    <li className={`row${th.next_delivery_at ? " will" : ""}`} style={{ viewTransitionName: `row-${titleName(th.id)}` }}>
      <Link className="open" to="/threads/$id" params={{ id: th.id }} viewTransition>
        <h3 style={{ viewTransitionName: titleName(th.id) }}>{th.text ?? t("threads.untitled")}</h3>
        <span className="next swap" key={th.next_delivery_at ?? "none"}>
          {th.next_delivery_at ? (
            <>
              <span className="will-t">{clock(th.next_delivery_at)}</span> {t("threads.nextStep")}
            </>
          ) : (
            t("threads.keptInMind")
          )}
        </span>
        <span className="meta">
          <Avatars people={th.people} />
          <span>{extra?.room ?? names(th.people)}</span>
          {th.reasoning === "abduced" && <span className="tag">{t("tag.guess")}</span>}
        </span>
      </Link>
      {extra?.offer && (
        <div className="ans">
          <OfferChips offerId={extra.offer} />
        </div>
      )}
    </li>
  );
}
