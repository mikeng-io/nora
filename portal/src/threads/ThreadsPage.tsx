import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { Fragment, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { flushSync } from "react-dom";
import { MessageCircle, Search } from "lucide-react";
import type { ThreadItem } from "../api/client";
import { q } from "../api/queries";
import { Near } from "../blocks/near";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { where } from "../circle/Events";
import { WaitingDrafts } from "../cards/Drafts";
import { OfferChips, useAsked, useWaits } from "../cards/OfferChips";
import { toTalk } from "../conversation/state";
import { listed, parts, t, tn } from "../i18n";
import { useNow } from "../now";
import { First, NoRooms } from "../shell/First";
import { FacePick } from "../shell/FacePick";
import { jump } from "../shell/Jump";
import { Avatars, nameOf, useNames } from "../shell/people";
import { Waiting } from "../shell/states";
import { Pull } from "../thread/Pull";
import { age, calendarDay, clock } from "../time";
import { Ahead } from "./Ahead";
import { beyond, threadName } from "./called";
import { stepsOf, threadsQuery, titleName } from "./data";
import { Where } from "./Facts";
import { useGroup } from "./group";
import { holdOrder, type Order } from "./heldOrder";
import { useOnMap, useThreadPlaces } from "./places";
import { Copy, Length } from "./sent";
import { ReadNotice } from "./ReadNotice";
import { UnitChoice } from "./UnitChoice";
import { threadTime } from "./when";

/** How long a list that was read waits for what stands above it, in ms. */
const DRAFTS_WAIT = 700;

export function ThreadsPage({ unit: chosen, who }: { unit?: string; who?: string }) {
  const { units, unit, again, answered, complete, error } = useGroup(chosen);
  // Words that wait stand above the list, so neither is shown before both have been read once: whichever came late would move the other.
  // Both are handed down: a second asker that came after a failure would ask it all over again.
  const drafts = useQuery(q.drafts), list = useThreads(unit?.id);
  // What the small maps of the rows are drawn from, beside the list and not once it shows that it is needed.
  useQuery(q.mapPlaces);
  const came = useRef(false);
  const listed = unit ? !list.isLoading : answered || !!error, [enough, setEnough] = useState(false);
  // A list that is there does not wait long for the drafts; they may come late and move it once.
  useEffect(() => { if (!listed) return; const timer = setTimeout(() => setEnough(true), DRAFTS_WAIT); return () => clearTimeout(timer); }, [listed]);
  came.current ||= listed && (!drafts.isLoading || enough);
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("threads.title")}</h1>
        </div>
        {/* A phone has no menu beside the page to look for something from. */}
        <button className="ib seeks" onClick={() => jump.set(true)} aria-label={t("jump.label")}><Search className="i" aria-hidden="true" /></button>
        {!again && units.length > 1 && <UnitChoice to="/" units={units} current={unit} />}
      </div>
      {came.current ? (
        <>
          <WaitingDrafts drafts={drafts} />
          <ReadNotice error={error} what={t("read.rooms")} />
          {!answered && !again && !error && <Waiting what={t("read.threads")} like="rows" />}
          {unit && <UnitThreads key={unit.id} threads={list} who={who} />}
          {answered && units.length === 0 && <NoRooms complete={complete} />}
        </>
      ) : <Waiting what={t("read.threads")} like="rows" />}
    </div>
  );
}

/** What goes on between the people first, then what Nora does for them. */
const WHOSE = [["people", "threads.ours"], ["nora", "threads.noras"]] as const;

const useThreads = (unit: string | undefined) => useInfiniteQuery({ ...threadsQuery(unit ?? ""), enabled: !!unit });

/** Where in time a thread stands, the nearest first: what has a time to come, then by when it last changed. */
const SPELLS = ["dated", "today", "week", "month", "older"] as const;
type Spell = (typeof SPELLS)[number];
function spellOf(th: ThreadItem, now: number): Spell {
  if (threadTime(th, now) || stepsOf(th, now)[0]?.at) return "dated";
  const days = calendarDay(now) - calendarDay(Date.parse(th.changed_at));
  return days < 1 ? "today" : days < 7 ? "week" : days < 31 ? "month" : "older";
}
/** So many rows are read at one look, without being parted by time. */
const ONE_LOOK = 8;

function UnitThreads({ threads, who }: { threads: ReturnType<typeof useThreads>; who: string | undefined }) {
  const byId = useMemo(() => {
    const m = new Map<string, ThreadItem>();
    for (const page of threads.data?.pages ?? []) for (const th of page.payload?.items ?? []) if (!m.has(th.id)) m.set(th.id, th);
    return m;
  }, [threads.data]);
  const pages = useMemo(() => (threads.data?.pages ?? []).map((page) => (page.payload?.items ?? []).map((th) => th.id)), [threads.data]);
  const [held, setHeld] = useState<Order | null>(null);
  const { shown, waiting } = holdOrder(held, pages);
  const shownKey = shown.join("\n");
  useEffect(() => {
    if (threads.data && (held?.ids.join("\n") !== shownKey || held.pages !== pages.length)) setHeld({ ids: shownKey ? shownKey.split("\n") : [], pages: pages.length });
  }, [threads.data, held, shownKey, pages.length]);

  const list = useRef<HTMLDivElement>(null);
  const takeNewOrder = () => {
    const apply = () => flushSync(() => setHeld({ ids: [...byId.keys()], pages: pages.length }));
    if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      // Only now is each row a picture of its own. On the way to another page they would all be taken, and that is felt.
      const rows = list.current!;
      rows.dataset.moves = "";
      void document.startViewTransition(apply).finished.finally(() => delete rows.dataset.moves);
    }
    else apply();
  };

  const items = shown.map((id) => byId.get(id)).filter((th): th is ThreadItem => !!th);
  const go = useNavigate(), faces = useMemo(() => facesOf([...byId.values()]), [byId]);
  const those = who ? items.filter((th) => th.people.some((p) => p.id === who)) : items;
  // Whoever is chosen is named, though no thread that was read so far is about them.
  const known = useQuery(q.people).data?.payload?.items, chosen = who ? faces.find((p) => p.id === who) ?? known?.find((p) => p.id === who) ?? { id: who, name: null } : null;
  const pick = (id: string | null) => void go({ to: "/", search: (s) => ({ ...s, who: id ?? undefined }), replace: true, resetScroll: false });
  const rooms = new Set(items.map((th) => th.room?.id)).size > 1;
  const now = useNow();
  const partly = threads.data?.pages.some((page) => page.payload?.complete === false);

  /** How many threads there were when more were asked for. The keyboard goes on at the first of them that is shown, since the button may be gone by then. */
  const asker = useRef<HTMLButtonElement>(null), before = useRef<number | null>(null);
  useEffect(() => {
    if (before.current === null || items.length <= before.current) return;
    const came = new Set(items.slice(before.current).map((th) => th.id));
    if ([document.body, asker.current].includes(document.activeElement as HTMLButtonElement)) [...list.current!.querySelectorAll<HTMLElement>(".row")].find((r) => came.has(r.dataset.id!))?.querySelector<HTMLElement>(".open")!.focus({ preventScroll: true });
    before.current = null;
  }, [items.length]); // eslint-disable-line react-hooks/exhaustive-deps
  const more = () => {
    if (threads.isFetchingNextPage) return;
    before.current = items.length;
    void threads.fetchNextPage().then((got) => { if (got.isFetchNextPageError) before.current = null; });
  };
  const trouble = <ReadNotice error={threads.error} what={t("read.threads")} shownAt={threads.data ? threads.dataUpdatedAt : undefined} />;

  return (
    <>
      {items.length > 0 && <Ahead threads={items} />}
      {threads.isPending && <Waiting what={t("read.threads")} like="rows" />}
      {items.length > 0 && !items.some((th) => stepsOf(th, now).length || (th.event && threadTime(th, now))) && <p className="soft">{t("threads.nothingPlanned")}</p>}
      {!threads.isFetchNextPageError && trouble}
      {waiting && (
        <p className="note" role="status">
          {t("threads.changed")}
          <button className="b sm" onClick={takeNewOrder}>{t("threads.show")}</button>
        </p>
      )}
      {threads.data && items.length === 0 && !partly && (
        <First of="threads" title="threads.none">
          <p className="soft">{t("threads.noneBrings")}</p>
          <button className="b pri" onClick={toTalk}><MessageCircle className="i" aria-hidden="true" />{t("threads.begin")}</button>
        </First>
      )}
      {items.length > ONE_LOOK && <FacePick faces={faces} who={who} label={t("threads.filter")} pick={pick} />}
      {chosen && threads.data && <p className="onlyone" role="status">{t(those.length ? "graph.only" : "threads.noneOf", { name: nameOf(chosen) })}<button className="b sm" onClick={() => pick(null)}>{t("threads.everyone")}</button></p>}
      <div className="both-lists" ref={list}>
        {WHOSE.map(([whose, name]) => {
          const mine = those.filter((th) => th.whose === whose), spells = mine.length > ONE_LOOK ? SPELLS.map((spell) => [spell, mine.filter((th) => spellOf(th, now) === spell)] as const) : [[null, mine] as const];
          return mine.length > 0 && (
            <section key={whose}>
              <h2 className="going">{t(name)}</h2>
              {spells.map(([spell, rows]) => rows.length > 0 && (
                <Fragment key={spell}>
                  {spell && <p className="spell" id={`${whose}-${spell}`}>{t(`threads.when.${spell}`)}{!threads.hasNextPage && <span aria-hidden="true">{rows.length}</span>}</p>}
                  <ol className="line threads" data-spell={spell ?? undefined} aria-labelledby={spell ? `${whose}-${spell}` : undefined}>
                    {rows.map((th, i) => <ThreadRow key={th.id} thread={th} now={now} rooms={rooms} first={!i} last={i === rows.length - 1} />)}
                  </ol>
                </Fragment>
              ))}
            </section>
          );
        })}
      </div>
      {those.some((th) => th.event?.places.some((p) => !p.id && p.point)) && <p className="small soft">{t("event.placeData")}</p>}
      {partly && <p className="small soft">{t("read.partly")}</p>}
      {threads.isFetchNextPageError && trouble}
      {threads.hasNextPage && (
        <button ref={asker} className="b" style={{ marginTop: 16 }} onClick={more} aria-disabled={threads.isFetchingNextPage}>
          {t("threads.more")}
        </button>
      )}
    </>
  );
}

/** Whom these threads are about, whoever has the most of them first. */
function facesOf(threads: ThreadItem[]) {
  const by = new Map<string, { person: ThreadItem["people"][number]; count: number }>();
  for (const { people } of threads) for (const person of people) by.set(person.id, { person, count: (by.get(person.id)?.count ?? 0) + 1 });
  return [...by.values()].sort((a, b) => b.count - a.count).map((f) => f.person);
}

/** What matters now in a thread, on one line: when and where it takes place, else what is still open. */
function useMatters(th: ThreadItem, now: number): string | null {
  const when = threadTime(th, now), week = useWeek([]);
  if (when) return parts([when, th.event && where(week, th.event)]);
  const open = th.parts.filter((p) => p.sort === "question" && !p.earlier).map(threadName);
  return open.length ? t("threads.stillOpen", { what: listed(open) }) : null;
}

/** When a thread last changed: how long ago within a week, and its day beyond. */
const lately = (at: string, now: number) => (calendarDay(now) - calendarDay(Date.parse(at)) < 7 ? age(at) : clock(at));

function ThreadRow({ thread: th, now, rooms, first, last }: { thread: ThreadItem; now: number; /** Whether the rows are from more than one room, so that each says which. */ rooms: boolean; first: boolean; last: boolean }) {
  const offer = useAsked(th.offer), waits = useWaits(offer);
  const names = useNames();
  const { places, toCome } = useThreadPlaces(th), onMap = useOnMap(th.id, places);
  const says = beyond({ summary: th.summary, text: null }, threadName(th))[0];
  const [step] = stepsOf(th, now), matters = useMatters(th, now) ?? (step?.at || says ? null : step?.text);
  return (
    <li className={`row${step?.at ? " will" : ""}`} data-id={th.id} style={{ "--row": `row-${titleName(th.id)}` } as CSSProperties}>
      <Pull first={first} last={last} />
      <div className="threadr">
        <Link className="open" data-pic={th.picture ? "" : undefined} to="/threads/$id" params={{ id: th.id }} viewTransition>
          <h3 className={th.title || !th.text ? undefined : "clause"} style={{ viewTransitionName: titleName(th.id) }}>{threadName(th)}</h3>
          {says && <p className="says">{says}</p>}
          <span className="meta">
            <Avatars people={th.people} />
            {matters && <span className="matters">{matters}</span>}
            {step?.at && <span className="will-t swap" key={step.at}>{t("room.nextAt", { time: clock(step.at) })}</span>}
            {th.room && (rooms || !(says || matters || step?.at)) && <Where room={th.room} />}
            {!th.room && !(says || matters || step?.at) && <span>{names(th.people)}</span>}
            {waits && <span className="tag cu">{t("threads.waitsOnYou")}</span>}
            {th.reasoning === "abduced" && <span className="tag">{t("tag.guess")}</span>}
            <time dateTime={th.changed_at}>{lately(th.changed_at, now)}</time>
            {!!th.items_since && <span className="since" title={tn("thread.newSince", th.items_since)}>{tn("threads.fresh", th.items_since)}</span>}
          </span>
          {th.picture && <span className="row-pic" aria-hidden="true"><Copy key={th.picture.id} picture={th.picture} /><Length picture={th.picture} /></span>}
        </Link>
        {places.length > 0 ? (
          <Link className="thumb" {...(onMap ? { to: "/circle", search: onMap } : { to: "/threads/$id", params: { id: th.id } })} aria-label={onMap ? t("threads.onMap", { place: listed(places.map((p) => p.name)) }) : threadName(th)} viewTransition>
            {/* Drawn once somebody comes near it: a long list has many. */}
            <Near high={110}><CityPicture points={places.map((p) => p.at)} marks={places.map((p) => ({ key: p.key, at: p.at }))} tilt={places.length === 1} margin={30} closest={15.6} /></Near>
          </Link>
        ) : toCome > 0 && <span className="thumb waits" aria-hidden="true"><Waiting what={t("read.map")} like="map" /></span>}
        {offer && <div className="ans"><OfferChips key={offer.id} id={offer.id} given={offer} /></div>}
      </div>
    </li>
  );
}
