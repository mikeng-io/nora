import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { flushSync } from "react-dom";
import type { ThreadItem } from "../api/client";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { AnswerChips, useInvite } from "../circle/Events";
import { OfferChips } from "../cards/OfferChips";
import { listed, t } from "../i18n";
import { Arches } from "../shell/icons";
import { Avatars, useNames } from "../shell/people";
import { Pull } from "../thread/Pull";
import { clock } from "../time";
import { Ahead } from "./Ahead";
import { threadsQuery, titleName, unitsOf, type Unit } from "./data";
import { holdOrder } from "./heldOrder";
import { useThreadPlaces } from "./places";
import { ReadNotice } from "./ReadNotice";

export function ThreadsPage({ unit: chosen }: { unit?: string }) {
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const unit = units.find((u) => u.id === chosen) ?? units[0];
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("threads.title")}</h1>
        </div>
        <Link className="b over" to="/graph" viewTransition><Arches />{t("nav.graph")}</Link>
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
          {listed(u.rooms) || t("threads.ownUnit")}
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

  return (
    <>
      {items.length > 0 && <Ahead threads={items} />}
      {threads.data && !items.some((th) => th.next_delivery_at) && <p className="soft">{t("threads.nothingPlanned")}</p>}
      <ReadNotice error={threads.error} what={t("read.threads")} shownAt={threads.data ? threads.dataUpdatedAt : undefined} />
      {waiting && (
        <p className="note" role="status">
          {t("threads.changed")}
          <button className="b sm" onClick={takeNewOrder}>{t("threads.show")}</button>
        </p>
      )}
      {threads.data && items.length === 0 && <p className="soft">{t("threads.none")}</p>}
      {items.length > 0 && <h2 className="going">{t("threads.goingOn")}</h2>}
      <ol className="line threads">
        {items.map((th, i) => <ThreadRow key={th.id} thread={th} first={!i} last={i === items.length - 1} />)}
      </ol>
      {threads.hasNextPage && (
        <button className="b" style={{ marginTop: 16 }} onClick={() => threads.fetchNextPage()} disabled={threads.isFetchingNextPage}>
          {t("threads.more")}
        </button>
      )}
    </>
  );
}

function ThreadRow({ thread: th, first, last }: { thread: ThreadItem; first: boolean; last: boolean }) {
  const beside = useQuery(q.threadExtra(th.id));
  const extra = beside.data?.payload;
  const offer = useQuery({ ...q.offer(extra?.offer ?? ""), enabled: !!extra?.offer }).data?.payload;
  const names = useNames();
  const places = useThreadPlaces(th.id);
  const invite = useInvite(th.id);
  const step = th.next.find((s) => s.next_delivery_at === th.next_delivery_at);
  return (
    <li className={`row${th.next_delivery_at ? " will" : ""}`} style={{ viewTransitionName: `row-${titleName(th.id)}` }}>
      <Pull first={first} last={last} />
      <div className="threadr">
        <Link className="open" to="/threads/$id" params={{ id: th.id }} viewTransition>
          <h3 style={{ viewTransitionName: titleName(th.id) }}>{th.text ?? t("threads.untitled")}</h3>
          <span className="next swap" key={th.next_delivery_at ?? "none"}>
            {th.next_delivery_at ? (
              <>
                <span className="will-t">{clock(th.next_delivery_at)}</span> {step?.text ?? t("threads.nextStep")}
              </>
            ) : (
              <span className="soft">{t("threads.keptInMind")}</span>
            )}
          </span>
          <span className="meta">
            <Avatars people={th.people} />
            <span>{th.room ?? names(th.people)}</span>
            {((offer && !offer.mine) || invite?.open) && <span className="tag cu">{t("threads.waitsOnYou")}</span>}
            {th.reasoning === "abduced" && <span className="tag">{t("tag.guess")}</span>}
          </span>
        </Link>
        {places.length > 0 && (
          <Link className="thumb" to="/circle" search={invite ? { event: th.id } : { place: places[0]!.id }} aria-label={t("threads.onMap", { place: listed(places.map((p) => p.name)) })} viewTransition>
            <CityPicture points={places.map((p) => p.at)} marks={places.map((p) => ({ key: p.id, at: p.at }))} tilt={places.length === 1} margin={30} closest={15.6} />
          </Link>
        )}
        {beside.error && <div className="ans"><ReadNotice error={beside.error} what={t("read.extra")} /></div>}
        {(extra?.offer || invite?.open) && (
          <div className="ans">
            {extra?.offer ? <OfferChips offerId={extra.offer} /> : <AnswerChips event={invite!.event} />}
          </div>
        )}
      </div>
    </li>
  );
}
