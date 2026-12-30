import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { CalendarDays, MapPin, UsersRound, type LucideIcon } from "lucide-react";
import { lazy, useEffect, useRef } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useGallery } from "../pictures/data";
import { Strip } from "../pictures/Strip";
import { Pin } from "../shell/drawings";
import { Glaze } from "../shell/Glaze";
import { Late } from "../shell/Late";
import { Avatar, Avatars, useNames } from "../shell/people";
import { RoomLine } from "../shell/rooms";
import { NotThere, Nothing, Waiting } from "../shell/states";
import { Held } from "../threads/ReadNotice";
import { knownTogether, metAt, useWeek, type Part, type Week } from "./data";
import { EventRow, EventView } from "./Events";
import { showAt, startOf, toggleKind, useInstant, view, type Kind } from "./moment";
import { Partly, toMap, Unread, UnservedMapParts } from "./panelShared";
import { Block } from "./parts";
import { PersonDay, PersonRow } from "./PersonDay";
import { peopleAt, PlaceRow, PlaceView } from "./PlaceView";
import { usePeople } from "./signal";
import { dayWords, spanOf, useWhereNow } from "./words";

export { PlaceRow, Unread };

/** Comes by itself: few open it, and what draws it is large. */
const Add = lazy(() => import("./Add").then((m) => ({ default: m.Add })));

const KINDS: [Kind, LucideIcon][] = [["people", UsersRound], ["events", CalendarDays], ["places", MapPin]];

/** Everything on the map, in words: everyone, or the person, place, event or day being looked at. */
export function Panel() {
  const { who, place, event, adding: wanted, day } = view.use();
  const adding = wanted;
  const week = useWeek([0, day]);
  const { people, error, complete } = usePeople();
  const box = useRef<HTMLDivElement>(null);
  const shown = adding ? "add" : who ?? place ?? event ?? (day > 0 ? `day${day}` : "all");
  useFocus(box, shown);
  const person = week.tracks(0).find((tr) => tr.person.id === who)?.person;
  const at = place ? week.placeOf(place) : undefined;
  const coming = week.events.find((c) => c.event.thread === event);
  // What an address or a link leads to may be gone, or not be this person's to see: the two are not told apart.
  // Of a list that was not read whole nothing is said to be missing.
  const told = (part: Part) => part === "whole" || part === "unserved";
  const missing = (!!who && !!people && !person && (complete || people.some((p) => p.person.id === who))) || (!!place && !at && told(week.places)) || (!!event && !coming && told(week.coming));
  // Turned to another day, somebody who is looked at stays, though nothing of them may be there.
  const track = person && (week.tracks(day).find((tr) => tr.person.id === person.id) ?? { person, legs: [] });
  // What was asked for is waited for, and nothing else is put in its place meanwhile.
  const waits = (!people && !error && (!!who || week.places === "waits")) || (!!place && !at && week.places === "waits") || (!!event && !coming && week.coming === "waits");
  const body = adding ? <Late meanwhile={<Waiting many={4} />}><Add week={week} kind={adding} /></Late>
    : waits ? <Waiting what={t("read.map")} many={4} />
    : track ? <PersonDay week={week} track={track} />
    : at ? <PlaceView place={at} />
    : coming ? <EventView week={week} coming={coming} />
    : day > 0 && !missing && week.coming !== "unserved" ? <DayAhead week={week} day={day} />
    : <>{missing && <NotThere>{t("circle.notThere")}</NotThere>}<Everyone week={week} /></>;
  return (
    <Glaze className="panel">
      <div className="scrolls" ref={box}><div className="in swap" key={shown}>{body}</div></div>
    </Glaze>
  );
}

/** After a choice the heading of what was chosen takes the focus, and on the way back the row it was chosen from. */
function useFocus(box: { current: HTMLDivElement | null }, shown: string) {
  const was = useRef(shown);
  useEffect(() => {
    const from = was.current, el = box.current;
    was.current = shown;
    if (from === shown || !el) return;
    const on = document.activeElement;
    // Only where the row that was pressed has gone, or the choice was made on the map. Somebody who types elsewhere goes on.
    const lost = !on || on === document.body;
    if (shown !== "all") {
      el.scrollTo({ top: 0 });
      toMap(el);
      if (lost || on.closest(".marks")) el.querySelector<HTMLElement>("h2[tabindex]")?.focus({ preventScroll: true });
    } else if (lost) (el.querySelector<HTMLElement>(`[data-row="${CSS.escape(from)}"]`) ?? el.querySelector<HTMLElement>("button, a"))?.focus();
  }, [box, shown]);
}

function Everyone({ week }: { week: Week }) {
  const { day, hidden: off, live } = view.use();
  const { people: all, complete, isPending } = usePeople(), gallery = useGallery();
  const where = useWhereNow();
  const now = useInstant();
  const names = useNames();
  const d = week.day(day);
  const tracks = week.tracks(day);
  const others = (all ?? []).filter((p) => p.sharing !== "sharing");
  const together = knownTogether(d).filter((g) => g.from <= now || day < 0);
  const kinds = KINDS.filter(([kind]) => kind === "people" || week[kind === "events" ? "coming" : "places"] !== "unserved");
  const people = !off.includes("people");
  const away = !live && d.part === "unserved";
  // Of what could not be read, or not whole, it is not known that there is nothing.
  const known = [week.places, week.coming].every((part) => part === "whole" || part === "unserved");
  const nobody = !!all && complete && known && !all.length && !week.read.places.length && !week.events.length && day === 0;
  return (
    <>
      {kinds.length > 1 && <Kinds kinds={kinds} />}
      <Unread week={week} days={[day]} />
      {away && <UnservedMapParts week={week} />}
      {nobody && <Nothing drawn={<Pin />}><p>{t("circle.nothing")}</p>{week.coming === "whole" && week.places === "whole" && <p>{t("circle.nothingPlanned")}</p>}</Nothing>}
      {people && !away && <Block title={t("circle.people")}>
        {day !== 0 && d.part === "waits" && <Waiting what={t("read.theDay")} many={3} />}
        <Partly week={week} day={day} />
        {day !== 0 && d.part === "whole" && !tracks.length && <p className="soft">{t("circle.noMovement")}</p>}
        <ul className="list">
          {tracks.map((tr) => <PersonRow key={tr.person.id} week={week} track={tr} />)}
          {others.map(({ person }) => (
            <li key={person.id}>
              <Link className="li" to="/people/$id" params={{ id: person.id }}>
                <Avatar person={person} />
                <div><b>{names([person])}</b><div className="small soft">{where(person.id, now)}</div></div>
              </Link>
            </li>
          ))}
          {/* Whoever shares no position is named only by the read of positions. */}
          {isPending && <li><Waiting what={t("read.whereabouts")} many={1} /></li>}
          <li>
            <Link className="li" to="/nora" viewTransition>
              <img className="nv" src={emblem} alt="" />
              <div><b>Nora</b><div className="small soft">{t("circle.noraLine")}</div></div>
            </Link>
          </li>
        </ul>
        {!complete && <p className="small soft">{t("read.partly")}</p>}
      </Block>}
      {people && together.length > 0 && (
        <Block title={t("circle.together")}>
          <ul className="list">
            {together.map((g) => (
              <li key={g.id}>
                <button className="li" onClick={(e) => (showAt((g.from + Math.min(g.to, g.until)) / 2, [g.place ? week.placeOf(g.place)?.at : null]), toMap(e.currentTarget))}>
                  <div>
                    <b>{metAt(week, g, names)}</b>
                    <div className="small soft">{spanOf(g, g.until, g.people.map((p) => p.id))}</div>
                  </div>
                  <Avatars people={g.people} />
                </button>
              </li>
            ))}
          </ul>
        </Block>
      )}
      {day === 0 && !off.includes("events") && !nobody && (week.events.length > 0 || week.coming === "whole") && (
        <Block title={t("circle.coming")}>
          {!week.events.length && <p className="soft">{t("circle.noEvents")}</p>}
          <ul className="list">{week.events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>
          {week.coming === "partly" && <p className="small soft">{t("read.partly")}</p>}
        </Block>
      )}
      {!off.includes("places") && (["home", "saved"] as const).map((kind) => {
        const places = week.read.places.filter((p) => p.kind === kind);
        return places.length > 0 && (
          <Block key={kind} title={t(`place.${kind}`)}>
            <ul className="list">{places.map((p) => <PlaceRow key={p.id} place={p} here={peopleAt(week, p, now, day, live)} />)}</ul>
          </Block>
        );
      })}
      {!off.includes("places") && week.places === "partly" && <p className="small soft">{t("read.partly")}</p>}
      {/* The newest pictures are of no day gone by. */}
      {gallery && !away && <Strip />}
      <Rooms />
      {!away && <UnservedMapParts week={week} />}
    </>
  );
}

function Kinds({ kinds }: { kinds: typeof KINDS }) {
  const { hidden } = view.use();
  return (
    <div className="kinds" role="group" aria-label={t("circle.shown")}>
      {kinds.map(([kind, Icon]) => (
        <button key={kind} aria-pressed={!hidden.includes(kind)} onClick={() => toggleKind(kind)}>
          <Icon className="i" aria-hidden="true" />
          {t(`circle.${kind}`)}
        </button>
      ))}
    </div>
  );
}

function Rooms() {
  const rooms = useQuery(q.rooms);
  return (
    <Block title={t("circle.rooms")}>
      <Held read={rooms} what={t("read.rooms")}>{({ items }) => (
        <ul className="list">
          {items.map((r) => (
            <li key={r.id}>
              <Link className="li" to="/rooms/$id" params={{ id: r.id }}>
                <RoomLine room={r} />
              </Link>
            </li>
          ))}
        </ul>
      )}</Held>
    </Block>
  );
}

function DayAhead({ week, day }: { week: Week; day: number }) {
  const hidden = view.use().hidden.includes("events");
  const events = week.events.filter((c) => c.day === day);
  return (
    <>
      <h2 tabIndex={-1}>{dayWords(startOf(day))}</h2>
      <Unread week={week} days={[]} />
      {week.coming === "waits" && <Waiting what={t("read.events")} />}
      {hidden ? <div className="row1 dayword"><span className="soft">{t("circle.eventsHidden")}</span><button className="b sm" onClick={(e) => (e.currentTarget.closest(".in")!.querySelector("h2")!.focus(), toggleKind("events"))}>{t("circle.showEvents")}</button></div>
        : week.coming === "whole" && events.length === 0 && <p className="soft dayword">{t(week.events.length ? "circle.nothingAhead" : "circle.noEvents")}</p>}
      {!hidden && <ul className="list">{events.map((c) => <EventRow key={c.event.thread} week={week} coming={c} />)}</ul>}
    </>
  );
}
