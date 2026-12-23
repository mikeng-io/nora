// What the screens need that Nora's API does not serve yet, typed as the screens use it.
// It is a proposal for the API, answered from the sample until a route exists: when one
// merges, the screen moves to the generated types and its entry here goes.
import { answered, demo, sampled } from "./demo";
import type { Action } from "./managed";
import { sampleProposed } from "./sample/proposed";


export type Outcome = "ok" | "nothing_found" | "unavailable";
export type Read<T> = { outcome: Outcome; when: string; payload: T | null };
/** How somebody proves again that it is them: by signing in, or with the passkey or second factor that they set up. */
export type ProofStep = "sign_in" | "second_factor";
/** What became of an operation; one that is incomplete was done in part. `needs_proof` is the reason when the last proof is missing or too old. */
export type Act = { outcome: "complete" | "incomplete" | "denied" | "rejected" | "unavailable"; reason?: string; step?: ProofStep };

export type Person = { id: string; name: string };

/** What a portal message was asked about, carried as a reference and never as text. */
export type AskedAbout = { kind: "thread" | "person" | "place" | "document" | "row"; id: string; label: string };

/** Words waiting for a person's yes. The room hears `said_as: text`. `text` is null where Nora may not say it, `room` where the person may not see it now; `uncertain` may have arrived. */
export type Draft = {
  id: string; room: string | null; said_as: string; text: string | null; open_until: string;
  state: "waiting" | "approved" | "sent" | "lapsed" | "refused" | "uncertain"; reason: "expired" | "replaced" | "not_allowed" | "guard" | "unreachable" | null;
};

/** Which step a running pass is at, in plain words; never its content. */
export type Progress = { step: "reading" | "looking" | "drafting" | "writing" } | null;

/* What lies on the map besides people's positions, each a read of its own (docs/design/web/map.md). */

/** Longitude, then latitude. */
export type LngLat = [number, number];
/** A list, and whether all of it could be read. */
export type Whole<T> = { items: T[]; complete: boolean };
/** What a place is to the people on the map: a home, one somebody saved, or one they go to. */
export type MapPlace = {
  id: string; name: string; kind: "home" | "saved" | "public"; use: "food" | "coffee" | "sport" | "work" | "outdoors" | null;
  /** Whose home it is or who saved it, and the words they saved it with. Nobody, when no person saved it here. */
  by: Person[]; note: string | null;
  /** The room whose location circle may see it; none for a public place. */
  circle: string | null;
  at: LngLat; radius_m: number | null;
  /** There when the viewer may rename or remove it. */
  revision: number | null;
};
export type Answer = "going" | "maybe" | "no";
/** Something with a place and a time: a thread, seen on the map. Several places are a choice still open. */
export type MapEvent = {
  /** `room` is where the matter is, and so who sees each answer. */
  thread: string; title: string; room: string; use: "food" | "sport" | "repair" | "gathering";
  /** The day it is on, as YYYY-MM-DD, and the time once one is known. */
  date: string; from: string | null; to: string | null; part: "morning" | null;
  /** Each place by its id; one the viewer may not see by its name alone. */
  places: string[];
  /** Who made it, and what each person invited has answered. */
  by: Person; people: { person: Person; answer: Answer | null }[];
};
type Coordinate = { latitude: number; longitude: number };
/** A place as a day names it: without an id where only its street is known. */
export type PlaceName = { id: string | null; name: string };
/** A time somebody stayed somewhere, cut to the day asked for. No place where its name is not known, or not the viewer's to know. */
export type Stay = { id: string; person: Person; place: PlaceName | null; since: string; until: string; coordinate: Coordinate | null };
/** A trip between two stays with the positions received on it. By train, the stations its line passes, in the order it reaches them. */
export type Trip = {
  id: string; person: Person; from_place: PlaceName | null; to_place: PlaceName | null; since: string; until: string;
  kind: "driving" | "train" | "unknown"; line: Coordinate[]; stations: { name: string; at: LngLat }[];
};
/** A time the people named stayed at one place together. */
export type Together = { id: string; people: Person[]; place: PlaceName | null; since: string; until: string };
/** The rail line rides are drawn on, and its stations. */
export type Rail = { line: LngLat[]; stations: { name: string; at: LngLat }[] };
/** Where the viewer usually goes at a time still to come today. */
export type Guess = { place: string; about: string; why: string };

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
  thread: string; offer: string | null; stoppable: boolean;
};

/** How a person chose to be drawn, for everyone who may see them. What they left open their id decides. */
export type Look = { hue: number | null; shape: string | null; eyes: string | null; mouth: string | null };

/** Who is signed in, which Nora says, and whether they are the operator, which she does not say yet. */
export type Me = { person: Person; operator: boolean };

/** A list as Nora answers it. `complete` is false when there is more that she could not bring. */
export type Page<T> = { items: T[]; order: string; complete: boolean; next_cursor: string | null };
/** Something she can do here, in words for people. Those are English, and may be missing. */
export type Tool = { id: string; title: string; group: "chat" | "memory" | "people" | "places" | "web" | "social" | "media" | "music" | "documents" | "computer" | "jobs" | "other"; description: string | null };
/** How she gets something done: written for her, or learned in one unit. All after `when` is null for one that was written. */
export type Skill = {
  id: string; title: string; kind: "authored" | "learned"; when: string | null; unit: string | null;
  /** When she wrote it as it now reads, and how many deeds and corrections it rests on. */
  learned_at: string | null; rests_on: number | null;
  /** `new` until she put it to use, `weakened` when it failed more often than it worked. */
  state: "new" | "holding" | "weakened" | null;
};

/** An app that acts for its person. Its name is its own claim; `kinds` are the operations it may submit, null every one its person may; `current` is the one that asks. */
export type ClientGrant = { id: string; claimed_name: string; kinds: string[] | null; approved_at: string; current: boolean };
export type Passkey = { id: string; label: string; added_at: string };
export type Choices = { social_reading: boolean };

/* What nobody can ask of Nora yet in Manage: who is in reach and holds nothing, their accounts, and changing any of it. */

/** Somebody in reach, with their accounts there by label, never by a full number or handle. `ready` is whether they can prove themselves as whoever looks after a place must. Null is what is not known. */
export type Managed = { person: Person; suspended: boolean | null; ready: boolean | null; accounts: { platform: string; label: string | null }[] };
export type ManageOp = { kind: "allow" | "deny" | "retract_allow" | "retract_deny"; subject: string | "anyone"; actions: Action[]; place: string };
/** The same; `still` is what is allowed after a statement was taken back, or null where that could not be told. */
export type Done = Act & { still?: Action[] | null };

/** The proposed calls, answered from the sample; with no network, or with Nora herself asked, none of them answers. */
export const proposed = new Proxy(sampleProposed, {
  get(calls, name: keyof typeof sampleProposed) {
    const away = async () => ({ outcome: "unavailable", when: new Date().toISOString(), payload: null });
    return demo.offline.get() || !sampled ? away : (...asked: unknown[]) => answered(() => (calls[name] as (...asked: unknown[]) => unknown)(...asked));
  },
});
