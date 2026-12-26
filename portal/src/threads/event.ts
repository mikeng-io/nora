// What takes place, as a thread tells of it: when, where, who asked for it, and what those who were asked said.
import type { Schemas, ThreadItem } from "../api/client";
import type { LngLat } from "../api/proposed";
import { calendar } from "../time";
import { called } from "./called";

type Person = Schemas["PersonRef"];
/** The options of every invitation, by their ids. */
export const ANSWERS = ["going", "maybe", "no"] as const;
export type Answer = (typeof ANSWERS)[number];
/** Only what Nora was told is there: a day may have no hour, and nothing may say who asked. Several places are a choice still open. */
export type Event = {
  thread: string; unit: string; title: string | null;
  /** The day it is on, as YYYY-MM-DD, and the time once one is known. */
  date: string | null; from: string | null; to: string | null; part: Schemas["ThreadEvent"]["part_of_day"];
  /** Whether that day is not when it takes place but the one it has to be done by, and whether it has passed with nothing done. */
  due: boolean; overdue: boolean;
  places: Schemas["ThreadPlace"][];
  by: Person | null;
  /** The open question who comes, and everyone it was put to with their answer. Without one there are only the people the thread is about. */
  invitation: Schemas["OfferItem"] | null;
  people: { person: Person; answer: Answer | null }[];
};

export function eventOf({ id, unit, text, title, event, offer, people }: ThreadItem): Event | null {
  if (!event) return null;
  const { since, until, date, part_of_day, places, created_by, due, overdue } = event, invitation = offer?.kind === "invitation" ? offer : null;
  const said = (person: Person) => ANSWERS.find((a) => invitation?.options.some((o) => o.id === a && o.people.some((p) => p.id === person.id))) ?? null;
  return {
    thread: id, unit, title: called({ title, text }), date: date ?? (since ? calendar.dateAt(Date.parse(since)) : null), from: since ?? null, to: until ?? null, part: part_of_day ?? null, due, overdue,
    places, by: created_by ?? null, invitation, people: (invitation?.people ?? people).map((person) => ({ person, answer: said(person) })),
  };
}

/** Where an event is on the map: at a place that was saved, or at one that Nora found by its name. */
export type Spot = { key: string; name: string; at: LngLat; saved: boolean };
/** The saved places among those of an event, by their ids. */
export const placesOf = ({ places }: Pick<Event, "places">) => places.flatMap(({ id }) => id ?? []);
