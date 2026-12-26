import { Link } from "@tanstack/react-router";
import { ExternalLink, MessageCircle } from "lucide-react";
import { OfferChips, useAsked } from "../cards/OfferChips";
import { askAbout } from "../conversation/state";
import { inLanguage, t } from "../i18n";
import { Avatar, Avatars, nameOf, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { useAsks } from "../threads/data";
import type { Event } from "../threads/event";
import { ReadNotice } from "../threads/ReadNotice";
import { calendar, dayLabel, dayOrClock, hourMinute, lastOf, minuteOf } from "../time";
import { beginsAt, type Coming, type Week } from "./data";
import { pickEvent, pickPlace, startOf } from "./moment";
import { Block, EventMark, Head, PlaceMark } from "./parts";

export const titleOf = ({ title }: Pick<Event, "title">) => title ?? t("threads.untitled");

/** "Tonight, 20:00", "Wednesday, 19:30", "Tuesday, in the morning", "Friday to Sunday", or the day alone while no more is known. A day it has to be done by is told as that: "By Friday". */
export function eventTime({ event, day }: Coming): string {
  if (event.due) return event.overdue ? t("event.overdue", { day: dayLabel(startOf(day)) }) : day ? t("event.due", { day: dayLabel(startOf(day)) }) : t("event.dueToday");
  // Once it has begun on an earlier day, only its end is still to come.
  if (day < 0 && event.to) return t("span.until", { time: dayOrClock(event.to, true) });
  const at = beginsAt({ event, day });
  const which = day ? dayLabel(startOf(day)) : t(event.from && minuteOf(at) >= 18 * 60 ? "event.tonight" : "circle.today");
  const ends = event.to && Date.parse(event.to), later = !!ends && calendar.dateAt(lastOf(event.to!)) !== event.date;
  const time = event.from ? (ends && !later ? t("event.span", { from: hourMinute(at), to: hourMinute(ends) }) : hourMinute(at)) : event.part && t(`event.${event.part}`);
  const begins = time ? t("event.when", { day: which, time }) : which;
  return later ? t("event.span", { from: begins, to: dayOrClock(event.to!, true) }) : begins;
}

const either = inLanguage((l) => new Intl.ListFormat(l, { type: "disjunction" }));
/** Where it is, by name; while several places are open they are said to be. */
export function where(week: Week, { places }: Pick<Event, "places">): string {
  const names = places.map((p) => (p.id && week.placeOf(p.id)?.name) || p.name).filter((n): n is string => !!n);
  // One of two alone would read as settled.
  if (!names.length || names.length < places.length) return "";
  return names.length > 1 ? t("circle.unsettled", { places: either().format(names) }) : names[0]!;
}

/** Who asked for it, where Nora can say so. */
export function useAskedBy(): (event: Event) => string | null {
  const me = useMe()?.person.id;
  return ({ by, people, invitation }) => by && (by.id === me ? t("event.made") : t(invitation && people.some((p) => p.person.id === me) ? "event.invitedBy" : "event.madeBy", { name: nameOf(by, true) }));
}

/** An event in a list: beside the map it turns the map there, and `linked` from another page it opens the map. On the page of somebody else, `of`, it says what they answered and asks the viewer nothing. */
export function EventRow({ week, coming, linked = false, of }: { week: Week; coming: Coming; linked?: boolean; of?: string | undefined }) {
  const { event } = coming, { invitation } = event;
  const asked = useAsked(invitation);
  const theirs = event.people.find((p) => p.person.id === of);
  const row = (
    <>
      <EventMark />
      <div>
        <b>{titleOf(event)}</b>
        <div className="small"><span className="will-t">{eventTime(coming)}</span></div>
        <div className="small soft">{where(week, event)}</div>
        {of && event.by?.id === of ? <div className="small">{t("event.madeBy", { name: nameOf(event.by, true) })}</div> : theirs && invitation && <div className="small">{t(theirs.answer ? `event.${theirs.answer}` : "event.noAnswer")}</div>}
      </div>
      <Avatars people={event.people.filter((p) => !invitation || p.answer === "going").map((p) => p.person)} />
    </>
  );
  return (
    <li>
      {linked ? <Link className="li" to="/circle" search={{ event: event.thread }} viewTransition>{row}</Link> : <button className="li" onClick={() => pickEvent(event.thread)}>{row}</button>}
      {asked && !of && <div className="ans"><OfferChips key={asked.id} id={asked.id} given={asked} /></div>}
    </li>
  );
}

/** Those it is about, or once they were asked everyone with their answer. */
export function EventPeople({ event }: { event: Event }) {
  const names = useNames();
  return (
    <ul className="list">
      {event.people.map(({ person, answer }) => (
        <li key={person.id}>
          <div className="li">
            <Avatar person={person} />
            <div><b>{names([person])}</b></div>
            {event.invitation && <span className={`small swap${answer === "going" ? "" : " soft"}`} key={answer ?? "none"}>{t(answer ? `event.${answer}` : "event.noAnswer")}</span>}
          </div>
        </li>
      ))}
    </ul>
  );
}

/** The way to a place that nobody saved, on a map elsewhere. Nothing is told to it before somebody goes there. */
export const Elsewhere = ({ words, name }: { words?: string | null; name: string | null }) => words && (
  <a className="b sm" href={`https://www.google.com/maps/search/?${new URLSearchParams({ api: "1", query: words })}`} target="_blank" rel="noreferrer noopener" aria-label={`${t("event.googleMapsOf", { place: name ?? words })}, ${t("nav.newTab")}`}>
    {t("event.googleMaps")}<ExternalLink className="i" aria-hidden="true" />
  </a>
);

/** Says of places that nobody saved that Nora found them, and whose data tells where they are. */
export function Found({ week, event }: { week: Week; event: Pick<Event, "places"> }) {
  const found = week.spotsOf(event).filter((s) => !s.saved).length;
  return found > 0 && <p className="small soft">{t(found > 1 ? "event.foundThem" : "event.found")} {t("event.placeData")}</p>;
}

/** One event: when, where, who is coming, and the viewer's own answer. */
export function EventView({ week, coming }: { week: Week; coming: Coming }) {
  const { event } = coming, { invitation } = event, by = useAskedBy()(event), asks = useAsks();
  return (
    <>
      <Head
        mark={<EventMark />} title={titleOf(event)} line={eventTime(coming)}
        {...(by && { side: by })}
      />
      {invitation && (invitation.can_pick || invitation.mine) && (
        <Block title={t("event.areYou")}>
          <OfferChips id={invitation.id} given={invitation} />
        </Block>
      )}
      {event.places.length > 0 && <Block title={t(event.places.length > 1 ? "event.whereOpen" : "event.where")}>
        <ReadNotice error={week.failed.find((f) => f.what === "places")?.error} what={t("read.places")} />
        <ul className="list">
          {event.places.map(({ id, name, words }, i) => {
            const place = id ? week.placeOf(id) : undefined;
            return (
              <li key={id ?? i}>
                {place ? (
                  <button className="li" onClick={() => pickPlace(place.id)}>
                    <PlaceMark place={place} />
                    <div><b>{place.name}</b></div>
                  </button>
                ) : <div className="li"><div><b>{name ?? t("event.unnamedPlace")}</b></div><Elsewhere words={words} name={name} /></div>}
              </li>
            );
          })}
        </ul>
        <Found week={week} event={event} />
      </Block>}
      {event.people.length > 0 && <Block title={t("event.who")}>
        <EventPeople event={event} />
      </Block>}
      <div className="acts">
        <Link className="b" to="/threads/$id" params={{ id: event.thread }} viewTransition>{t("circle.openThread")}</Link>
        {asks(event) && <button className="ib" aria-label={t("circle.askThis")} onClick={() => askAbout({ kind: "thread", id: event.thread, label: titleOf(event) })}>
          <MessageCircle className="i" aria-hidden="true" />
        </button>}
      </div>
    </>
  );
}
