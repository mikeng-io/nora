import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { MessageCircle } from "lucide-react";
import { useRef } from "react";
import { refers } from "../api/messages";
import { proposed, type Answer, type MapEvent } from "../api/proposed";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { Avatar, Avatars, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { hourMinute, minuteOf, weekdayOf } from "../time";
import { beginsAt, useWeek, type Coming, type Week } from "./data";
import { pickEvent, pickPlace, startOf } from "./moment";
import { Block, EventMark, Head, PlaceMark } from "./parts";

const ANSWERS: Answer[] = ["going", "maybe", "no"];

/** "Tonight, 20:00", "Wednesday, 19:30" or "Tuesday, in the morning". */
export function eventTime({ event, day }: Coming): string {
  const at = beginsAt({ event, day });
  const evening = minuteOf(at) >= 18 * 60;
  const which = day ? weekdayOf(startOf(day), true) : t(evening ? "event.tonight" : "circle.today");
  const time = event.from ? (event.to ? t("event.span", { from: hourMinute(at), to: hourMinute(Date.parse(event.to)) }) : hourMinute(at)) : t("event.morning");
  return t("event.when", { day: which, time });
}

function where(week: Week, event: MapEvent): string {
  const names = event.places.map(week.nameOf), [a, b] = names;
  // One of two alone would read as settled.
  if (!a || names.includes(null)) return "";
  return b ? t("circle.unsettled", { places: t("circle.or", { a, b }) }) : a;
}

/** Someone's own place in an event: they made it, they were invited, and whether an answer is still owed. */
function mineIn(event: MapEvent, me: string | undefined) {
  const mine = event.people.find((p) => p.person.id === me);
  const made = event.by.id === me;
  return { made, invited: !!mine && !made, open: !!mine && !made && !mine.answer, answer: mine?.answer ?? null };
}
const useMine = (event: MapEvent) => mineIn(event, useMe()?.person.id);

/** The event a thread is about, and where the viewer stands in it. */
export function useInvite(thread: string): (Coming & { invited: boolean; open: boolean }) | null {
  const coming = useWeek()?.events.find((c) => c.event.thread === thread);
  const me = useMe()?.person.id;
  return coming ? { ...coming, ...mineIn(coming.event, me) } : null;
}

export function AnswerChips({ event }: { event: MapEvent }) {
  const { answer } = useMine(event);
  const { act, busy, failure } = useAct();
  const client = useQueryClient();
  const say = async (a: Answer) => {
    if (busy) return;
    await act(() => proposed.answerEvent(event.thread, a));
    void client.invalidateQueries({ queryKey: q.mapEvents.queryKey });
  };
  return (
    <>
      <div className="quickopts" role="group" aria-label={t("event.areYou")}>
        {ANSWERS.map((a) => (
          // Switched off, the one that was pressed would lose the keyboard's place on the page.
          <button key={a} type="button" className="chip" aria-disabled={busy || undefined} aria-pressed={answer === a} onClick={() => void say(a)}>{t(`event.${a}`)}</button>
        ))}
      </div>
      <p className="small soft">{t("event.whoSees", { room: event.room })}</p>
      {failure}
    </>
  );
}

/** An event in a list: beside the map it turns the map there, and `linked` from another page it opens the map. On the page of somebody else, `of`, it says what they answered and asks the viewer nothing. */
export function EventRow({ week, coming, linked = false, of }: { week: Week; coming: Coming; linked?: boolean; of?: string | undefined }) {
  const { event } = coming;
  const { open } = useMine(event);
  // Once answered here they stay, with the answer on them, for as long as the row does.
  const asked = useRef(open);
  asked.current ||= open;
  const theirs = event.people.find((p) => p.person.id === of);
  const row = (
    <>
      <EventMark event={event} />
      <div>
        <b>{event.title}</b>
        <div className="small"><span className="will-t">{eventTime(coming)}</span></div>
        <div className="small soft">{where(week, event)}</div>
        {theirs && <div className="small">{event.by.id === of ? t("event.madeBy", { name: event.by.name }) : t(theirs.answer ? `event.${theirs.answer}` : "event.noAnswer")}</div>}
      </div>
      <Avatars people={event.people.filter((p) => p.answer === "going").map((p) => p.person)} />
    </>
  );
  return (
    <li>
      {linked ? <Link className="li" to="/circle" search={{ event: event.thread }} viewTransition>{row}</Link> : <button className="li" onClick={() => pickEvent(event.thread)}>{row}</button>}
      {asked.current && !of && <div className="ans"><AnswerChips event={event} /></div>}
    </li>
  );
}

export function EventPeople({ event }: { event: MapEvent }) {
  const names = useNames();
  return (
    <ul className="list">
      {event.people.map(({ person, answer }) => (
        <li key={person.id}>
          <div className="li">
            <Avatar person={person} />
            <div><b>{names([person])}</b></div>
            <span className={`small swap${answer === "going" ? "" : " soft"}`} key={answer ?? "none"}>{t(answer ? `event.${answer}` : "event.noAnswer")}</span>
          </div>
        </li>
      ))}
    </ul>
  );
}

/** One event: when, where, who is coming, and the viewer's own answer. */
export function EventView({ week, coming }: { week: Week; coming: Coming }) {
  const { event } = coming;
  const { made, invited } = useMine(event);
  return (
    <>
      <Head
        mark={<EventMark event={event} />} title={event.title} line={eventTime(coming)}
        side={made ? t("event.made") : t(invited ? "event.invitedBy" : "event.madeBy", { name: event.by.name })}
      />
      {invited && (
        <Block title={t("event.areYou")}>
          <AnswerChips event={event} />
        </Block>
      )}
      <Block title={t(event.places.length > 1 ? "event.whereOpen" : "event.where")}>
        {week.places === "waits" && <Waiting what={t("read.places")} many={1} />}
        <ReadNotice error={week.failed.find((f) => f.what === "places")?.error} what={t("read.places")} />
        <ul className="list">
          {event.places.map((id) => {
            const place = week.placeOf(id), name = week.nameOf(id);
            return name && (
              <li key={id}>
                {place ? (
                  <button className="li" onClick={() => pickPlace(id)}>
                    <PlaceMark place={place} />
                    <div><b>{place.name}</b></div>
                  </button>
                ) : <div className="li"><div><b>{name}</b></div></div>}
              </li>
            );
          })}
        </ul>
      </Block>
      <Block title={t("event.who")}>
        <EventPeople event={event} />
      </Block>
      <div className="acts">
        <Link className="b" to="/threads/$id" params={{ id: event.thread }} viewTransition>{t("circle.openThread")}</Link>
        {refers("thread") && <button className="ib" aria-label={t("circle.askThis")} onClick={() => askAbout({ kind: "thread", id: event.thread, label: event.title })}>
          <MessageCircle className="i" aria-hidden="true" />
        </button>}
      </div>
    </>
  );
}
