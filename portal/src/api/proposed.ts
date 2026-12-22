// What the screens need that Nora's API does not serve yet, typed as the screens use it.
// It is a proposal for the API, answered from the sample until a route exists: when one
// merges, the screen moves to the generated types and its entry here goes.
import { demo, sampled } from "./demo";
import { sampleProposed } from "./sample/proposed";

export type Outcome = "ok" | "nothing_found" | "unavailable";
export type Read<T> = { outcome: Outcome; when: string; payload: T | null };
export type Act = { outcome: "complete" | "denied" | "rejected" | "unavailable"; reason?: string };

export type Person = { id: string; name: string };

/** What a portal message was asked about, carried as a reference and never as text. */
export type AskedAbout = { kind: "thread" | "person" | "place" | "document" | "row"; id: string; label: string };

/** Words of an earlier line that a message answers. The line is the reference; the words are only shown. */
export type Quoted = { line: string; text: string };

/** Words waiting for a person's yes. It lapses when what it says is no longer so, and a guard may refuse it. */
export type Draft = { id: string; room: string; text: string; state: "waiting" | "sent" | "lapsed" | "refused" };

/** Which step a running pass is at, in plain words; never its content. */
export type Progress = { step: "reading" | "looking" | "drafting" | "writing" } | null;

/* The map read: where a day went, for the people the viewer may see (docs/design/web/map.md). */

/** Longitude, then latitude. */
export type LngLat = [number, number];
/** What a place is to the people on the map: a home, one somebody saved, or one they go to. */
export type MapPlace = {
  id: string; name: string; kind: "home" | "saved" | "public"; use: "food" | "coffee" | "sport" | "work" | "outdoors" | null;
  /** Whose home it is or who saved it, and the words they saved it with. */
  by: Person[]; note: string | null;
  /** The room whose location circle may see it; none for a public place. */
  circle: string | null;
  at: LngLat; radius_m: number | null;
};
export type Answer = "going" | "maybe" | "no";
/** Something with a place and a time: a thread, seen on the map. Several places are a choice still open. */
export type MapEvent = {
  /** `room` is where the matter is, and so who sees each answer. */
  thread: string; title: string; room: string; use: "food" | "sport" | "repair" | "gathering";
  /** Each place by its id; one the viewer may not see by its name alone. */
  from: string | null; to: string | null; part: "morning" | null; places: string[];
  /** Who made it, and what each person invited has answered. */
  by: Person; people: { person: Person; answer: Answer | null }[];
};
export type Stay = { kind: "stay"; place: string; from: string; to: string };
/** A trip's one line. By train, the stations the line passes, in the order it reaches them. */
export type Trip = {
  kind: "trip"; from_place: string; to_place: string; from: string; to: string;
  by: "road" | "foot" | "train"; line: LngLat[]; stations: { name: string; at: LngLat }[];
};
export type MapDay = {
  date: string;
  people: { person: Person; segments: (Stay | Trip)[] }[];
  together: { label: string; place: string; from: string; to: string; people: Person[] }[];
  events: MapEvent[];
};
export type MapWeek = {
  places: MapPlace[];
  days: MapDay[];
  /** The rail line rides are drawn on, and its stations. */
  rail: { line: LngLat[]; stations: { name: string; at: LngLat }[] };
  guess: { place: string; about: string; why: string } | null;
};

export type Offer = {
  id: string;
  thread: string;
  question: string;
  room: string;
  open_until: string | null;
  mine: string | null;
  options: { id: string; label: string; detail: string; place: MapPlace | null; picked_by: Person[] }[];
};

/** What a thread needs beyond the thread read: an open offer, and whether the viewer may stop it. */
export type ThreadExtra = {
  thread: string; offer: string | null; stoppable: boolean; stopped: boolean;
};

/** How a person chose to be drawn, for everyone who may see them. What they left open their id decides. */
export type Look = { hue: number | null; shape: string | null; eyes: string | null; mouth: string | null };

/** Who is signed in, which Nora says, and what they may open, which she does not say yet. */
export type Me = { person: Person; may_manage: boolean; operator: boolean };

export type NoraState = {
  state: "awake" | "resting" | "unavailable";
  doing: string | null;
  next_step: string | null;
  next_step_at: string | null;
};

export type Doctrine = { sections: { title: string; text: string }[] };
export type Tool = { name: string; description: string };
export type Skill = {
  name: string;
  when: string;
  kind: "authored" | "learned";
  learned_at: string | null;
  rests_on: number;
  standing: "holding" | "new" | "weakened" | null;
};
export type Lesson = { text: string; learned_at: string; from: string; times_borne_out: number };

export type FileItem = { id: string; name: string; kind: "export" | "attachment"; size: number; room: string | null; at: string; document: string | null };
export type ClientGrant = { id: string; client: string; kinds: string[]; granted_at: string; last_used: string | null };
export type Passkey = { id: string; label: string; added_at: string };
export type Choices = { social_reading: boolean };
export type Health = { part: string; detail: string; state: "working" | "down" | "unknown"; since: string | null };
export type Grant = { person: Person; action: string; where: string };

/* The graph read, `GET /v1/graph/rows`: what Nora holds, as rows with the lines that leave them (docs/design/web/graph.md).
   One unit, newest first, at most 500 rows to a page and 32 lines to a row; `since` bounds how far back it goes. */

export type GraphKind = "entity" | "item" | "aggregate" | "claim" | "intention";
export type GraphForm =
  | "person" | "nora" | "room" | "place" | "topic" | "document"
  | "message" | "photo" | "link" | "reaction" | "movement" | "lookup" | "sent" | "notice"
  | "exchange" | "outing" | "count" | "deed"
  | "fact" | "trait" | "guess" | "situation" | "lesson" | "culture"
  | "achieve" | "maintain";
/** Every line runs from the row that needs it to the row it needs. One to a row the viewer may not see is not there. */
export type GraphLine = { to: string; as: "cites" | "draws_on" | "rests_on" | "serves" | "closed_by" | "answers" | "about" };
export type GraphRow = {
  id: string; kind: GraphKind; form: GraphForm;
  /** Its sentence, or the words said. None where the words stay in a direct room. */
  text: string | null;
  /** When it happened or was decided; something that is simply there has none. */
  at: string | null;
  by: Person | null; room: { id: string; name: string } | null;
  /** How a belief was reached and how strongly it is held. */
  reasoning: "told" | "deduced" | "induced" | "abduced" | null; confidence: "low" | "medium" | "high" | null;
  /** A belief is current, settled once what it was about is over, or disputed by somebody it is not about. One that is retired, or
      that the person it is about disputes, never comes. */
  state: "open" | "settled" | "current" | "disputed" | null;
  due_at: string | null; ended_at: string | null; ending: "achieved" | "dropped" | "leaked" | "ceased" | "unknown" | null;
  /** The page of its own it has in the portal. */
  page: { kind: "thread" | "person" | "room" | "document" | "place"; id: string } | null;
  lines: GraphLine[];
};
export type GraphRows = { items: GraphRow[]; order: "newest"; complete: boolean; next_cursor: string | null };

/** The proposed calls, answered from the sample; with no network, or with Nora herself asked, none of them answers. */
export const proposed = new Proxy(sampleProposed, {
  get(calls, name: keyof typeof sampleProposed) {
    const away = async () => ({ outcome: "unavailable", when: new Date().toISOString(), payload: null });
    return demo.offline.get() || !sampled ? away : calls[name];
  },
});
