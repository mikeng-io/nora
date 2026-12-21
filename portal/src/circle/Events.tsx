import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { MessageCircle } from "lucide-react";
import { proposed, type Answer, type MapEvent } from "../api/proposed";
import { q } from "../api/queries";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { Avatar, Avatars, useNames } from "../shell/people";
import { hourMinute, weekdayOf } from "../time";
import { beginsAt, useWeek, type Coming, type Week } from "./data";
import { pickEvent, pickPlace, startOf } from "./moment";
import { Block, EventMark, Head, PlaceMark } from "./parts";

const ANSWERS: Answer[] = ["going", "maybe", "no"];

/** "Tonight, 20:00", "Wednesday, 19:30" or "Tuesday, in the morning". */
export function eventTime({ event, day }: Coming): string {
  const at = beginsAt({ event, day });
  const evening = new Date(at).getHours() >= 18;
  const which = day ? weekdayOf(startOf(day), true) : t(evening ? "event.tonight" : "circle.today");
  return `${which}, ${event.from ? hourMinute(at) : t("event.morning")}`;
}

function where(week: Week, event: MapEvent): string {
  const [a, b] = event.places.map(week.nameOf);
  return b ? t("circle.unsettled", { places: t("circle.or", { a: a!, b }) }) : a ?? "";
}

/** The signed-in person's own place in an event: the one who made it, or an answer still owed. */
export function useMine(event: MapEvent) {
  const me = useQuery(q.me).data?.payload?.person.id;
  const mine = event.people.find((p) => p.person.id === me);
  return { made: event.by.id === me, invited: !!mine && event.by.id !== me, answer: mine?.answer ?? null };
}

/** The event a thread is about, and whether the viewer was invited and has not answered. */
export function useInvite(thread: string): { event: MapEvent; open: boolean } | null {
  const event = useWeek()?.events.find((c) => c.event.thread === thread)?.event;
  const me = useQuery(q.me).data?.payload?.person.id;
  if (!event) return null;
  return { event, open: event.by.id !== me && event.people.some((p) => p.person.id === me && !p.answer) };
}

export function AnswerChips({ event }: { event: MapEvent }) {
  const { answer } = useMine(event);
  return (
    <div className="quickopts" role="group" aria-label={t("event.areYou")}>
      {ANSWERS.map((a) => (
        <button key={a} type="button" className="chip" aria-pressed={answer === a} onClick={() => void proposed.answerEvent(event.thread, a)}>{t(`event.${a}`)}</button>
      ))}
    </div>
  );
}

export function EventRow({ week, coming }: { week: Week; coming: Coming }) {
  const { event } = coming;
  const { invited, answer } = useMine(event);
  return (
    <li>
      <button className="li" onClick={() => pickEvent(event.thread)}>
        <EventMark event={event} />
        <div>
          <b>{event.title}</b>
          <div className="small"><span className="will-t">{eventTime(coming)}</span></div>
          <div className="small soft">{where(week, event)}</div>
        </div>
        <Avatars people={event.people.filter((p) => p.answer === "going").map((p) => p.person)} />
      </button>
      {invited && !answer && <div className="ans"><AnswerChips event={event} /></div>}
    </li>
  );
}

/** One event: when, where, who is coming, and the viewer's own answer. */
export function EventView({ week, coming }: { week: Week; coming: Coming }) {
  const { event } = coming;
  const names = useNames();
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
        <ul className="list">
          {event.places.map((id) => {
            const place = week.placeOf(id)!;
            return (
              <li key={id}>
                <button className="li" onClick={() => pickPlace(id)}>
                  <PlaceMark place={place} />
                  <div><b>{place.name}</b></div>
                </button>
              </li>
            );
          })}
        </ul>
      </Block>
      <Block title={t("event.who")}>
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
      </Block>
      <div className="acts">
        <Link className="b" to="/threads/$id" params={{ id: event.thread }} viewTransition>{t("circle.openThread")}</Link>
        <button className="ib" aria-label={t("circle.askThis")} onClick={() => askAbout({ kind: "thread", id: event.thread, label: event.title })}>
          <MessageCircle className="i" aria-hidden="true" />
        </button>
      </div>
    </>
  );
}
