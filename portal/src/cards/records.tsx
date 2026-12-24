import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, type LinkProps } from "@tanstack/react-router";
import { ArrowRight, Check, CircleAlert, CircleHelp, Clock, FileText, Send } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Schemas } from "../api/client";
import type { MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import type { CardProps, Props } from "../blocks/blocks";
import { Options } from "../blocks/Compare";
import { letter } from "../blocks/Places";
import { Inside, Near } from "../blocks/shared";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { dateOf, dayOf } from "../circle/moment";
import { legAt } from "../circle/movement";
import { knownUntil, whereAt } from "../circle/signal";
import { legName } from "../circle/words";
import { t } from "../i18n";
import { useNow } from "../now";
import { useAct } from "../shell/act";
import { PlaceIcon } from "../circle/parts";
import { Spool } from "../shell/icons";
import { Avatar, platformName, useNames } from "../shell/people";
import { threadName } from "../threads/called";
import { useRoomName } from "../shell/rooms";
import { threadQuery } from "../threads/data";
import { clock } from "../time";
import { inRoom, Missing, OfferChips, optionName, useOffer } from "./OfferChips";

type InCard<K> = Extract<CardProps<"Map">, K>;

/** Places the reader may see, side by side on a map. */
export function NamedPlaces({ ids }: InCard<{ ids: unknown }>) {
  const week = useWeek();
  const { error, data } = useQuery(q.mapPlaces);
  if (!data) return <Missing error={error} answered={false} what={t("read.map")} />;
  const places = ids.map(week.placeOf).filter((p): p is MapPlace => !!p);
  if (!places.length) return <Missing error={null} answered what="" />;
  return (
    <>
      <div className="bleed" aria-hidden="true">
        <Near high={144}><CityPicture points={places.map((p) => p.at)} marks={places.map((p, i) => ({ key: p.id, at: p.at, pin: <span className="bk-pin set">{letter(i)}</span> }))} margin={36} /></Near>
      </div>
      <ul className="bk-tags">{places.map((p, i) => <li key={p.id} className="tag"><b>{letter(i)}</b>{p.name}</li>)}</ul>
    </>
  );
}

/** Where people were at one moment. It opens there on the map. */
export function Moment({ at, people }: InCard<{ at: unknown }>) {
  const ms = Date.parse(at);
  const day = dayOf(ms);
  const week = useWeek([day]);
  const { error, data } = useQuery(q.stays(dateOf(day)));
  if (!data) return <Missing error={error} answered={false} what={t("read.map")} />;
  const seen = week.tracks(day).filter((track) => people.includes(track.person.id)).flatMap((track) => {
    const spot = whereAt(track, ms);
    return spot ? [{ track, mark: { key: track.person.id, at: spot, person: track.person } }] : [];
  });
  const until = seen[0] ? Math.min(ms, knownUntil(seen[0].track.person.id)) : 0;
  const leg = seen[0] && legAt(seen[0].track, until);
  if (!leg) return <Missing error={null} answered what="" />;
  return (
    <Link className="bleed moment" to="/circle" search={{ ...(people.length === 1 && { who: people[0] }), at }} viewTransition>
      <Near high={144}><CityPicture points={seen.map((s) => s.mark.at)} marks={seen.map((s) => s.mark)} closest={14.8} /></Near>
      <span className="both">
        <span><b>{legName(week, leg, until)}</b>, {clock(at)}</span>
        <span className="small soft">{t("talk.openMap")}</span>
      </span>
    </Link>
  );
}

type DraftItem = Schemas["DraftItem"];
const STANDS = { approved: Send, sent: Check, lapsed: Clock, refused: CircleAlert, uncertain: CircleHelp };

/** What became of a draft, or null while it still takes a yes. Nora may not have said yet that its time is over. */
function became({ state, reason, until }: DraftItem, now: number) {
  if (state !== "waiting") return { state, says: t(`draft.${reason ?? state}`) };
  return Date.parse(until) <= now ? { state: "lapsed" as const, says: t("draft.expired") } : null;
}

/** The exact words for a room, as it will hear them. Nothing is sent until they are approved, and then only these. */
export const Draft = ({ props: { id } }: { props: Props<"Draft"> }) => <DraftWords id={id} />;

/** The same, beginning with what a list said of it. Where it is `listed` with the others that wait, newer words stand there already. */
export function DraftWords({ id, known, knownAt, listed = false }: { id: string; known?: DraftItem; knownAt?: number; listed?: boolean }) {
  const given: Schemas["drafts.item"] | undefined = known && { outcome: "ok", when: "", from: { source: "graph.drafts", complete: true }, scope: null, trace: null, payload: known };
  const read = useQuery({ ...q.draft(id), initialData: given, initialDataUpdatedAt: knownAt }), client = useQueryClient(), now = useNow(), roomName = useRoomName();
  const { act, busy, failure } = useAct({ no_speaking: "act.noSpeaking", no_such_draft: "card.gone", draft_not_waiting: "draft.notWaiting" });
  const [pressed, setPressed] = useState(false);
  const draft = read.data?.payload, end = draft && became(draft, now);
  // The button that had the keyboard goes once it was pressed.
  const said = useRef<HTMLParagraphElement>(null), owed = useRef(false);
  useEffect(() => { if (end && owed.current) { owed.current = false; said.current!.focus(); } }, [end?.state]);
  if (!draft) return <Missing error={read.error} answered={!!read.data} what={t("read.words")} />;
  const send = async () => {
    if (busy) return;
    // What became of it may be read before this answer is here.
    owed.current = true;
    setPressed(true);
    await act(async (person) => {
      const { payload, ...done } = await submit("/v1/intake/operations", person, { kind: "approval", subject: id });
      // She says how it stands now, so the button does not come back until it is read again.
      const state = payload?.kind === "approval" ? payload.state : null;
      if (state) client.setQueryData(q.draft(id).queryKey, (was) => was?.payload ? { ...was, payload: { ...was.payload, state } } : was);
      else owed.current = false;
      return inRoom(done);
    });
    void client.invalidateQueries({ queryKey: ["draft"] });
  };
  const Mark = end && STANDS[end.state];
  return (
    <>
      <p className="small soft">{draft.room ? t("talk.draftTo", { room: roomName(draft.room, true), platform: platformName(draft.platform ?? "") }) : t("draft.toUnseen")}</p>
      {draft.text === null ? <p>{t("draft.unsayable")}</p> : <blockquote><b>{draft.said_as}</b>: {draft.text}</blockquote>}
      <p ref={said} role="status" tabIndex={-1} className={end ? `st ${end.state}` : "small soft"} hidden={!end && draft.text === null}>
        {Mark && <Mark className="i" aria-hidden="true" />}<span className="swap" key={end?.state}>{end ? end.says : t("draft.until", { time: clock(draft.until) })}</span>
      </p>
      {!end && draft.text !== null && (
        <button type="button" className="b pri" aria-disabled={busy} onClick={() => void send()}>
          {t(busy ? "talk.sending" : "talk.draftSend")}
        </button>
      )}
      {!(pressed && end) && failure}
      {pressed && !listed && draft.reason === "replaced" && draft.room && <Newer room={draft.room.id} than={id} />}
    </>
  );
}

/** The words that took the place of those somebody wanted to send: nothing went out, and these need a yes of their own. */
function Newer({ room, than }: { room: string; than: string }) {
  const read = useQuery(q.drafts), draft = read.data?.payload?.items.find((d) => d.id !== than && d.state === "waiting" && d.room?.id === room);
  if (!draft) return read.error ? <Missing error={read.error} answered={false} what={t("read.words")} /> : null;
  return <><b>{t("draft.newer")}</b><DraftWords id={draft.id} /></>;
}

type Way = { name: string; mark: ReactNode; to: Pick<LinkProps, "to" | "params" | "search">; /** What became of it since. */ now?: string | false };
/** The way to a record by its own read, so that one which no list holds any more, such as a thread that is over, is still found. */
function useWay(kind: Props<"Open">["kind"], id: string): { way: Way | null | undefined; error: unknown; answered: boolean } {
  const names = useNames(), at = { id };
  const thread = useQuery({ ...threadQuery(id), enabled: kind === "thread" }), paper = useQuery({ ...q.document(id), enabled: kind === "document" });
  const person = useQuery({ ...q.person(id), enabled: kind === "person" }), places = useQuery({ ...q.mapPlaces, enabled: kind === "place" });
  const th = thread.data?.payload, d = paper.data?.payload, p = person.data?.payload, place = places.data?.payload?.items.find((one) => one.id === id);
  const way = {
    thread: th && { name: threadName(th), mark: <Spool />, to: { to: "/threads/$id", params: at }, now: th.state === "settled" && t("card.over") },
    document: d && d.state !== "deleted" && { name: d.title, mark: <FileText className="i" aria-hidden="true" />, to: { to: "/documents/$id", params: at }, now: d.state === "archived" && t("documents.archived") },
    person: p && { name: names([p]), mark: <Avatar person={p} />, to: { to: "/people/$id", params: at } },
    place: place && { name: place.name, mark: <PlaceIcon place={place} />, to: { to: "/circle", search: { place: id } } },
  } satisfies Record<typeof kind, Way | null | undefined | false>;
  const { error, data } = { thread, document: paper, person, place: places }[kind];
  return { way: way[kind] || null, error, answered: !!data };
}

export function Open({ props: { kind, id } }: { props: Props<"Open"> }) {
  const { way, ...read } = useWay(kind, id);
  if (!way) return <Missing {...read} what={t("read.this")} />;
  return (
    <Link className="to" {...way.to} viewTransition>
      <span className="jm">{way.mark}</span>
      <span>{way.name}{way.now && <small className="soft">{way.now}</small>}</span>
      <ArrowRight className="i" aria-hidden="true" />
    </Link>
  );
}

export const Offer = ({ props: { id } }: { props: Props<"Offer"> }) => <OfferChips id={id} />;

/** An offer's options side by side. What can be picked and what it is called come from the offer; what she adds to each is hers. */
export function OfferCompare({ offer: id, options }: CardProps<"Compare">) {
  const { offer, over, busy, missing, foot, pick } = useOffer(id);
  if (!offer) return missing;
  return (
    <>
      <Options
        label={offer.question ?? t("offer.question")}
        of={offer.options.map((o) => {
          const option = o.id, label = optionName(offer, o);
          const hers = options.find((o) => o.id === option);
          const mine = offer.mine === option;
          return {
            facts: [], ...hers, title: label,
            act: <button type="button" className={hers?.best && !offer.mine ? "b pri" : "b"} disabled={over} aria-disabled={busy} aria-pressed={mine} aria-label={t(mine ? "offer.mine" : "offer.takeOne", { option: label })} onClick={() => void pick(option)}>{mine && <Check className="i" aria-hidden="true" />}{t(mine ? "offer.yours" : "offer.take")}</button>,
          };
        })}
      />
      {foot}
    </>
  );
}

export function Card({ props: { title, description }, children }: { props: Props<"Card">; children?: ReactNode }) {
  return (
    <div className="card">
      {title && <b>{title}</b>}
      {description && <p className="small soft">{description}</p>}
      <Inside value={true}>{children}</Inside>
    </div>
  );
}
