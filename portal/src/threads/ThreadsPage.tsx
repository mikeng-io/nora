import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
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
import { listed, parts, t } from "../i18n";
import { useNow } from "../now";
import { First, NoRooms } from "../shell/First";
import { jump } from "../shell/Jump";
import { Avatars, useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { Waiting } from "../shell/states";
import { Pull } from "../thread/Pull";
import { clock } from "../time";
import { Ahead } from "./Ahead";
import { beyond, threadName } from "./called";
import { stepsOf, threadsQuery, titleName } from "./data";
import { useGroup } from "./group";
import { holdOrder, type Order } from "./heldOrder";
import { useOnMap, useThreadPlaces } from "./places";
import { ReadNotice } from "./ReadNotice";
import { UnitChoice } from "./UnitChoice";
import { threadTime } from "./when";

/** How long a list that was read waits for what stands above it, in ms. */
const DRAFTS_WAIT = 700;

export function ThreadsPage({ unit: chosen }: { unit?: string }) {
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
          {unit && <UnitThreads key={unit.id} threads={list} />}
          {answered && units.length === 0 && <NoRooms complete={complete} />}
        </>
      ) : <Waiting what={t("read.threads")} like="rows" />}
    </div>
  );
}

/** What goes on between the people first, then what Nora does for them. */
const WHOSE = [["people", "threads.ours"], ["nora", "threads.noras"]] as const;

const useThreads = (unit: string | undefined) => useInfiniteQuery({ ...threadsQuery(unit ?? ""), enabled: !!unit });

function UnitThreads({ threads }: { threads: ReturnType<typeof useThreads> }) {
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
  const now = useNow();
  const partly = threads.data?.pages.some((page) => page.payload?.complete === false);

  /** How many threads there were when more were asked for. The keyboard goes on at the first that came, since the button may be gone by then. */
  const asker = useRef<HTMLButtonElement>(null), before = useRef<number | null>(null);
  useEffect(() => {
    if (before.current === null || items.length <= before.current) return;
    const came = new Set(items.slice(before.current).map((th) => th.id));
    if ([document.body, asker.current].includes(document.activeElement as HTMLButtonElement)) [...list.current!.querySelectorAll<HTMLElement>(".row")].find((r) => came.has(r.dataset.id!))!.querySelector<HTMLElement>(".open")!.focus({ preventScroll: true });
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
      <div className="both-lists" ref={list}>
        {WHOSE.map(([whose, name]) => {
          const those = items.filter((th) => th.whose === whose);
          return those.length > 0 && (
            <section key={whose}>
              <h2 className="going">{t(name)}</h2>
              <ol className="line threads">
                {those.map((th, i) => <ThreadRow key={th.id} thread={th} now={now} first={!i} last={i === those.length - 1} />)}
              </ol>
            </section>
          );
        })}
      </div>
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

/** What matters now in a thread, on one line: when and where it takes place, else what is still open or how it stands. */
function useMatters(th: ThreadItem, now: number): string | null {
  const when = threadTime(th, now), week = useWeek([]);
  if (when) return parts([when, th.event && where(week, th.event)]);
  const open = th.parts.filter((p) => p.sort === "question" && !p.earlier).map(threadName);
  return open.length ? t("threads.stillOpen", { what: listed(open) }) : beyond({ summary: th.summary, text: null }, threadName(th))[0] ?? null;
}

function ThreadRow({ thread: th, now, first, last }: { thread: ThreadItem; now: number; first: boolean; last: boolean }) {
  const offer = useAsked(th.offer), waits = useWaits(offer);
  const names = useNames(), roomName = useRoomName();
  const { places, toCome } = useThreadPlaces(th), onMap = useOnMap(th.id, places);
  const [step] = stepsOf(th, now), matters = useMatters(th, now) ?? (step?.at ? null : step?.text);
  return (
    <li className={`row${step?.at ? " will" : ""}`} data-id={th.id} style={{ "--row": `row-${titleName(th.id)}` } as CSSProperties}>
      <Pull first={first} last={last} />
      <div className="threadr">
        <Link className="open" to="/threads/$id" params={{ id: th.id }} viewTransition>
          <h3 className={th.title || !th.text ? undefined : "clause"} style={{ viewTransitionName: titleName(th.id) }}>{threadName(th)}</h3>
          <span className="meta">
            <span className="at-a-glance">
              <Avatars people={th.people} />
              {matters ? <span className="matters">{matters}</span> : step?.at ? <span className="will-t swap" key={step.at}>{clock(step.at)}</span> : <span>{th.room ? roomName(th.room) : names(th.people)}</span>}
            </span>
            {waits && <span className="tag cu">{t("threads.waitsOnYou")}</span>}
            {th.reasoning === "abduced" && <span className="tag">{t("tag.guess")}</span>}
          </span>
        </Link>
        {places.length > 0 ? (
          <Link className="thumb" to="/circle" search={onMap} aria-label={t("threads.onMap", { place: listed(places.map((p) => p.name)) })} viewTransition>
            {/* Drawn once somebody comes near it: a long list has many. */}
            <Near high={110}><CityPicture points={places.map((p) => p.at)} marks={places.map((p) => ({ key: p.id, at: p.at }))} tilt={places.length === 1} margin={30} closest={15.6} /></Near>
          </Link>
        ) : toCome > 0 && <span className="thumb waits" aria-hidden="true"><Waiting what={t("read.map")} like="map" /></span>}
        {offer && <div className="ans"><OfferChips key={offer.id} id={offer.id} given={offer} /></div>}
      </div>
    </li>
  );
}
