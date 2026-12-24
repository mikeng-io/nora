import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { flushSync } from "react-dom";
import { MessageCircle, Search } from "lucide-react";
import type { ThreadItem } from "../api/client";
import { q } from "../api/queries";
import { Near } from "../blocks/shared";
import { CityPicture } from "../circle/CityPicture";
import { WaitingDrafts } from "../cards/Drafts";
import { OfferChips, useAsked, useWaits } from "../cards/OfferChips";
import { toTalk } from "../conversation/state";
import { listed, t } from "../i18n";
import { useNow } from "../now";
import { First, NoRooms } from "../shell/First";
import { jump } from "../shell/Jump";
import { Avatars, useNames } from "../shell/people";
import { Waiting } from "../shell/states";
import { Pull } from "../thread/Pull";
import { clock } from "../time";
import { Ahead } from "./Ahead";
import { threadName } from "./called";
import { stepsOf, threadsQuery, titleName, type Unit } from "./data";
import { useGroup } from "./group";
import { holdOrder, type Order } from "./heldOrder";
import { useOnMap, useThreadPlaces } from "./places";
import { ReadNotice } from "./ReadNotice";
import { UnitChoice } from "./UnitChoice";
import { threadTime } from "./when";

export function ThreadsPage({ unit: chosen }: { unit?: string }) {
  const { units, unit, again, answered, complete, error } = useGroup(chosen);
  // Words that wait stand above the list, so neither is shown before both have been read once: whichever came late would move the other.
  // Both are handed down: a second asker that came after a failure would ask it all over again.
  const drafts = useQuery(q.drafts), list = useThreads(unit?.id);
  // What the small maps of the rows are drawn from, beside the list and not once it shows that it is needed.
  useQuery(q.mapPlaces);
  const came = useRef(false);
  came.current ||= !drafts.isLoading && (unit ? !list.isLoading : answered || !!error);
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

  const list = useRef<HTMLOListElement>(null);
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
    if ([document.body, asker.current].includes(document.activeElement as HTMLButtonElement)) list.current!.children[before.current]!.querySelector<HTMLElement>(".open")!.focus({ preventScroll: true });
    before.current = null;
  }, [items.length]);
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
      {items.length > 0 && !items.some((th) => stepsOf(th, now).length) && <p className="soft">{t("threads.nothingPlanned")}</p>}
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
      {items.length > 0 && <h2 className="going">{t("threads.goingOn")}</h2>}
      <ol className="line threads" ref={list}>
        {items.map((th, i) => <ThreadRow key={th.id} thread={th} now={now} first={!i} last={i === items.length - 1} />)}
      </ol>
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

function ThreadRow({ thread: th, now, first, last }: { thread: ThreadItem; now: number; first: boolean; last: boolean }) {
  const offer = useAsked(th.offer), waits = useWaits(offer);
  const names = useNames();
  const { places, toCome } = useThreadPlaces(th), onMap = useOnMap(th.id, places);
  const [step] = stepsOf(th, now), when = threadTime(th, now);
  return (
    <li className={`row${step?.at ? " will" : ""}`} style={{ "--row": `row-${titleName(th.id)}` } as CSSProperties}>
      <Pull first={first} last={last} />
      <div className="threadr">
        <Link className="open" to="/threads/$id" params={{ id: th.id }} viewTransition>
          <h3 className={th.short_name || !th.text ? undefined : "clause"} style={{ viewTransitionName: titleName(th.id) }}>{threadName(th)}</h3>
          {/* What comes at a time is told on the line above, so its words stand here only when it has none. */}
          {step?.text && !step.at && <span className="next soft">{step.text}</span>}
          <span className="meta">
            <Avatars people={th.people} />
            <span>{th.room ? th.room.name ?? t("room.unnamed") : names(th.people)}</span>
            {when ? <span>{when}</span> : step?.at && <span className="will-t swap" key={step.at}>{clock(step.at)}</span>}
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
