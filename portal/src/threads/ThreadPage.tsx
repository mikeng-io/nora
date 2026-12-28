import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Check, ChevronLeft, Film, MapPin, MessageCircle } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { askable } from "../api/messages";
import type { Schemas, ThreadClosed, ThreadDeed, ThreadDetail, ThreadRow } from "../api/client";
import { submit } from "../api/submit";
import { CityPicture } from "../circle/CityPicture";
import { dated, notOver, useWeek } from "../circle/data";
import { Elsewhere, EventPeople, eventTime, Found, useAskedBy, where } from "../circle/Events";
import { OfferChips, optionName, useOffer, type Offer } from "../cards/OfferChips";
import { askAbout } from "../conversation/state";
import { listed, parts, t, tn, type MessageKey } from "../i18n";
import { useNow } from "../now";
import { useAct } from "../shell/act";
import { Arches } from "../shell/icons";
import { Avatars, useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { age, clock } from "../time";
import { beyond, called, threadName } from "./called";
import { allThreads, inTime, listedThread, stepsOf, threadQuery, titleName, useAsks } from "./data";
import { Course } from "./Course";
import { eventOf, type Event, type Spot } from "./event";
import { Evidence, type Seen } from "./Evidence";
import { aged, Lit, useFewNames, Where } from "./Facts";
import { Note } from "./Note";
import { useOnMap, useThreadPlaces } from "./places";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "./ReadNotice";
import { ThreadLinks } from "./ThreadLinks";
import { spanTime } from "./when";

const step = { "--k": "14px" } as CSSProperties;

/** How a thread, a step or a deed ended, in words; an ending this list does not know is shown as it came. */
const OUTCOME: Record<string, MessageKey> = {
  achieved: "outcome.achieved", dropped: "outcome.dropped", leaked: "outcome.leaked", ceased: "outcome.ceased", unknown: "outcome.unknown",
  answered: "outcome.answered", silent: "outcome.silent", failed: "outcome.failed", cut_off: "outcome.cut_off",
};
const ended = (how: string) => (OUTCOME[how] ? t(OUTCOME[how]) : how);

/** Who has to do it and for whom, as far as that was said and may be told. */
function owedLine({ by, by_nora, to, to_nora }: Schemas["ThreadOwed"], names: ReturnType<typeof useNames>): string | null {
  const who = by ? names([by], true) : by_nora ? "Nora" : null, whom = to ? names([to], true) : to_nora ? "Nora" : null;
  if (who && whom) return t("thread.owed", { by: who, to: whom });
  return who ? t("thread.owedBy", { by: who }) : whom && t("thread.owedTo", { to: whom });
}

export function ThreadPage({ id }: { id: string }) {
  const client = useQueryClient();
  const thread = useQuery(threadQuery(id));
  const names = useNames(), fewNames = useFewNames();
  const [lit, light] = useState<string | null>(null), pointing = useMemo(() => ({ id: lit, light }), [lit]);
  const detail = thread.data?.payload ?? undefined;
  const head = detail ?? listedThread(client, id);
  const missing = thread.data?.outcome === "nothing_found";
  const title = head ? threadName(head) : t("threads.untitled");
  const { places, toCome } = useThreadPlaces(head), onMap = useOnMap(id, places), told = head ? eventOf(head) : null;
  // A day that is over is no plan any more. Beside a thread that goes on it would stand alone and say nothing.
  // A day it is only due by has nothing to stand over, so it is told in the line under the name.
  const day = dated(told), due = day && told!.due && !told!.places.length ? eventTime(day) : null, event = told && !due && ((day && notOver(day)) || !day || told.places.length || told.invitation || head?.state === "settled") ? told : null;
  /** Nora said that it is stopped, so that stands even before the thread is read again. */
  const [stopped, setStopped] = useState(false);
  const end = useRef<HTMLSpanElement>(null);
  useEffect(() => { if (stopped) end.current?.focus(); }, [stopped]);
  const over = stopped || head?.state === "settled", now = useNow(), span = head && spanTime(head, now);
  const anchor = detail?.anchor, owes = head?.owed && owedLine(head.owed, names);
  /** She no longer names a question once it is closed. One that was read here stays, with what was picked. */
  const asked = useRef<Offer | null>(null), offer = (asked.current = detail?.offer ?? asked.current);
  /** Until the thread is read, what the list showed it asking says where things will stand. */
  const asking = offer ?? (detail ? null : head?.offer ?? null);
  const asks = useAsks()({ unit: head?.unit }) && !!head && askable.thread(head) && !over, stops = !!detail?.stoppable && !over;

  return (
    <Lit value={pointing}><div className="in wide">
      <Link to="/" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("threads.title")}
      </Link>
      {missing ? (
        <NotThere title={t("thread.notThere")} />
      ) : !head ? (
        // It has no name until it is read.
        <>
          {thread.error && <h1>{t("read.thread")}</h1>}
          <ReadNotice error={thread.error} what={t("read.thread")} shownAt={thread.data ? thread.dataUpdatedAt : undefined} />
          {thread.isPending && <Waiting what={t("read.thread")} like="page" many={4} />}
        </>
      ) : (
        <>
          <h1 style={{ viewTransitionName: titleName(id) }}>{title}</h1>
          <div className="meta thread-top">
            <Avatars people={head.people} />
            <span title={names(head.people)}>{fewNames(head.people)}</span>
            {head.room && <Link className="tag" to="/rooms/$id" params={{ id: head.room.id }} viewTransition><Where room={head.room} /></Link>}
            {((!over && due) || span) && <span>{(!over && due) || span}</span>}
            {owes && !over && <span>{owes}</span>}
            {head.reasoning === "abduced" && <span className="tag">{t("tag.guess")}</span>}
            {head.kind === "situation" && !over && <span>{aged(head)}</span>}
            {head.changed_by && !over && <span>{t("thread.changedBy", { name: names([head.changed_by], true) })}</span>}
            <span ref={end} role="status" tabIndex={-1}>
              {head.ending ? parts([ended(head.ending), head.ended_at && clock(head.ended_at)]) : stopped ? t("outcome.dropped") : over && t("tag.settled")}
            </span>
          </div>
          <ReadNotice error={thread.error} what={t("read.thread")} shownAt={thread.data ? thread.dataUpdatedAt : undefined} />
          {/* What holds now, which a list only names, and her whole note behind it. */}
          <Note note={head} name={title} />
          {detail && (asks || anchor || stops) && <div className="acts">
            {anchor && <Link className="b" to="/graph" search={{ tell: anchor }} viewTransition><Film className="i" aria-hidden="true" />{t("graph.how")}</Link>}
            {anchor && <Link className="b" to="/graph" search={{ row: anchor }} viewTransition><Arches />{t("thread.inGraph")}</Link>}
            {asks && <button className="b" onClick={() => askAbout({ kind: "thread", id, label: title })}><MessageCircle className="i" aria-hidden="true" />{t("circle.askThis")}</button>}
            <Stop thread={detail} can={stops} done={() => setStopped(true)} />
          </div>}
          {detail && <Course thread={detail} />}
          <div className={event ? (asking && asking.kind !== "invitation" ? "cols" : "cols first") : "cols one"}>
            {detail && (
              <div className="matter">
                <Sections thread={detail} offer={offer?.kind === "invitation" && event ? null : offer} />
                {thread.data?.from.complete === false && <p className="small soft">{t("read.partly")}</p>}
              </div>
            )}
            {thread.isPending && <Waiting what={t("read.thread")} />}
            {event && (
              <div className="side">
                {places.length > 0 ? (
                  <Scene places={places} onMap={onMap} />
                ) : toCome > 0 && <div className="scene"><Waiting what={t("read.map")} like="map" /></div>}
                <TakesPlace event={event} asked={asking?.kind === "invitation" ? asking : null} pictured={(places.length || toCome) === 1 && event.places.length === 1} />
              </div>
            )}
          </div>
          {detail && <Beside thread={detail} />}
        </>
      )}
    </div></Lit>
  );
}

/** What else goes on in the same room, the newest first: the next thing one would look for. */
function Beside({ thread }: { thread: ThreadDetail }) {
  const { unit, room, id, parts: under } = thread, roomName = useRoomName();
  const all = useQuery({ ...allThreads(unit), enabled: !!room }).data?.payload?.items ?? [];
  const others = room ? all.filter((th) => th.room?.id === room.id && th.id !== id && !under.some((p) => p.thread === th.id)).sort((a, b) => Date.parse(b.changed_at) - Date.parse(a.changed_at)).slice(0, 4) : [];
  return others.length > 0 && <section className="blk beside"><h2>{t("thread.alsoIn", { room: roomName(room!) })}</h2><ThreadLinks threads={others} /></section>;
}

/** Where it is, as a small map that leads to the large one where that shows it too. */
function Scene({ places, onMap }: { places: Spot[]; onMap: ReturnType<typeof useOnMap> }) {
  const one = places.length === 1;
  const drawn = <CityPicture points={places.map((p) => p.at)} marks={places.map((p) => ({ key: p.key, at: p.at }))} tilt={one} closest={16} margin={32} foot={one ? 32 : 60} />;
  const said = one ? places[0]!.name : onMap ? t("frame.openMap") : listed(places.map((p) => p.name));
  const inside = <>{drawn}<span><MapPin className="i" aria-hidden="true" />{said}</span></>;
  return onMap ? <Link className="scene" to="/circle" search={onMap} viewTransition>{inside}</Link> : <div className="scene">{inside}</div>;
}

/** When and where it takes place, who asked for it and who comes. `pictured`: the place stands above it on the map, by its name. */
function TakesPlace({ event, asked, pictured }: { event: Event; asked: Offer | null; pictured: boolean }) {
  const week = useWeek(), day = dated(event), at = where(week, event), by = useAskedBy()(event);
  return (
    <section className="blk takes">
      <h2>{day ? eventTime(day) : t("event.where")}</h2>
      {at && !pictured && <p>{at}</p>}
      {event.places.some((p) => p.words) && <ul className="go-there">{event.places.map(({ name, words }, i) => words && <li key={i}>{event.places.length > 1 && <span>{name}</span>}<Elsewhere words={words} name={name} /></li>)}</ul>}
      <Found week={week} event={event} />
      {by && <p className="small soft">{by}</p>}
      {asked && (asked.can_pick || asked.mine) && <OfferChips id={asked.id} given={asked} />}
      {/* Without an answer to tell, they stand under the title already. */}
      {event.invitation && <EventPeople event={event} />}
    </section>
  );
}

const REFUSED: Partial<Record<string, MessageKey>> = {
  no_such_thread: "thread.notThere", already_ended: "thread.hadEnded", being_delivered: "thread.beingSent", owed_to_someone_else: "thread.notYours", owed_to_no_one_person: "thread.notYours",
};
/** Stopping cannot be undone, so it says what it does and is pressed once more. */
function Stop({ thread: { id, unit }, can, done }: { thread: ThreadDetail; can: boolean; done: () => void }) {
  const client = useQueryClient();
  const [asked, setAsked] = useState<boolean | null>(null);
  const { act, busy, failure } = useAct(REFUSED);
  const stop = async () => {
    if (busy) return;
    if (await act((person) => submit("/v1/intake/operations", person, { kind: "stop", unit, subject: id }))) done();
    for (const key of ["thread", "threads", "room-threads", "map", "graph"]) void client.invalidateQueries({ queryKey: [key] });
  };
  if (!can) return failure;
  if (!asked) return <button className="b" autoFocus={asked === false} onClick={() => setAsked(true)}>{t("thread.stop")}</button>;
  return (
    <div className="leave swap">
      <p className="small" id="stop-note">{t("thread.stopNote")}</p>
      <div>
        <button className="b sm" autoFocus aria-describedby="stop-note" aria-disabled={busy} onClick={() => { if (!busy) setAsked(false); }}>{t("thread.keep")}</button>
        <button className="b bad sm" aria-disabled={busy} onClick={() => void stop()}>{t(busy ? "thread.stopping" : "thread.stop")}</button>
      </div>
      {failure}
    </div>
  );
}

function Sections({ thread, offer }: { thread: ThreadDetail; offer: Offer | null }) {
  const steps = stepsOf(thread, useNow());
  // The newest of each sort says how it stands; the others are what was said before.
  const now = thread.parts.filter((p) => !p.earlier), before = thread.parts.filter((p) => p.earlier);
  return (
    <>
      {now.map((p) => (
        <section key={p.id} className="blk part">
          {p.sort === "question" ? <><h2>{t("thread.stillOpen")}</h2><h3><PartLink part={p} /></h3></> : <h2><PartLink part={p} /></h2>}
          <PartNote part={p} />
          {p.sort !== "question" && p.people.length > 0 && <Avatars people={p.people} />}
        </section>
      ))}
      {thread.rests_on.length > 0 && (
        <section className={steps.length ? "blk rests" : "blk"}>
          <h2>{t("seen.title")}</h2>
          <Evidence seen={thread.rests_on.map(seenOf)} />
        </section>
      )}
      {offer && <OfferBlock key={offer.id} given={offer} />}
      {(steps.length > 0 || (thread.state === "open" && thread.whose === "nora")) && <section className="blk comes">
        <h2>{t("thread.next")}</h2>
        <ol className="line">
          {steps.length === 0 && (
            <li style={step}>
              <div className="ev soft swap">{t("thread.nothingPlanned")}</div>
            </li>
          )}
          {steps.map((s) => (
            <li key={s.id} className={`swap${s.at ? " will" : ""}`} style={step}>
              <div className="ev">
                <div>
                  {s.at && <span className="will-t">{clock(s.at)}</span>}
                  <div>{s.own ? t("threads.nextStep") : s.thread ? <Link className="to" to="/threads/$id" params={{ id: s.thread }} viewTransition>{s.text ?? t("thread.aStep")}</Link> : s.text ?? t("thread.aStep")}</div>
                  {s.text && <Note note={{ text: s.note }} name={s.text} folded />}
                </div>
              </div>
            </li>
          ))}
        </ol>
      </section>}
      {thread.happened.length > 0 && (
        <section className="blk">
          <h2>{t("thread.happened")}</h2>
          <ol className="line">
            {inTime(thread.happened, happenedAt).map((h, i) => <Happened key={i} event={h} />)}
          </ol>
        </section>
      )}
      {before.length > 0 && (
        <details className="blk earlier-parts">
          <summary>{tn("thread.earlier", before.length)}</summary>
          <ul>{before.map((p) => <li key={p.id}><PartLink part={p} />{p.at && <span className="small soft">{clock(p.at)}</span>}<PartNote part={p} /></li>)}</ul>
        </details>
      )}
    </>
  );
}

function OfferBlock({ given }: { given: Offer }) {
  const { offer, over, busy, missing, foot, pick } = useOffer(given.id, given);
  if (!offer) return missing;
  return (
    <section className="blk">
      <h2>{offer.question ?? t("offer.question")}</h2>
      <div className="opts">
        {offer.options.map((o) => (
          <button key={o.id} className="opt" aria-pressed={offer.mine === o.id} disabled={over} aria-disabled={busy} onClick={() => void pick(o.id)}>
            <span className="ol">
              <span><b>{offer.mine === o.id && <Check className="i" aria-hidden="true" />}{optionName(offer, o)}</b></span>
              <Avatars people={o.people} />
            </span>
          </button>
        ))}
      </div>
      {foot}
    </section>
  );
}

type Part = Schemas["ThreadPart"];
const PartLink = ({ part }: { part: Part }) => <Link className="to" to="/threads/$id" params={{ id: part.thread }} viewTransition>{threadName(part)}</Link>;
/** What holds now in a part of the thread; the whole of it stands on its own page. */
function PartNote({ part }: { part: Part }) {
  const [says] = beyond(part, threadName(part));
  return says ? <p className="noted">{says}</p> : null;
}

/** What a row is called: a note of Nora's by its name, and what somebody said as they said it. */
const hers = (row: ThreadRow) => !!row.part || row.form === "intention";
const rowName = (row: ThreadRow) => (hers(row) ? called(row) : row.text);
function seenOf(row: ThreadRow): Seen {
  const { id, at, text, by, room, attached } = row;
  if (!hers(row)) return { id, at, text: row.form === "media" ? null : text, sent: attached, room: room ?? null, by: row.by_nora ? "nora" : by ?? null, as: "said" };
  const guess = row.part === "guess" || row.reasoning === "abduced", since = row.items_since ? tn("thread.newSince", row.items_since) : null;
  return {
    id, at, text: rowName(row), by: "nora", as: "told", note: row, guess, gone: row.state === "retired", disputed: row.state === "disputed",
    below: parts([at && (guess ? age(at) : clock(at)), since]),
  };
}

const happenedAt = (event: ThreadClosed | ThreadDeed) => (event.kind === "deed" ? event.at : event.ended_at);
function Happened({ event }: { event: ThreadClosed | ThreadDeed }) {
  const when = happenedAt(event);
  const how = event.kind === "deed" ? event.outcome : event.ending;
  const by = event.kind === "closed" ? event.closed_by && rowName(event.closed_by) : null, name = called(event);
  return (
    <li style={step} className="swap">
      <div className="ev">
        <div>
          <div>{name ?? t("thread.aStepTaken")}</div>
          {name && <Note note={event} name={name} folded />}
          <div className="small soft">
            {[how && ended(how), when && clock(when), by, event.kind === "deed" && event.incomplete ? t("thread.incomplete") : null]
              .filter(Boolean)
              .join(" · ")}
          </div>
        </div>
      </div>
    </li>
  );
}
