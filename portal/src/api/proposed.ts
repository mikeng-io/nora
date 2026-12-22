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

/* What whoever looks after a unit reads and changes there (docs/design/web/manage.md). Every read holds only what the one
   who asks may manage, and each verdict is Nora's own. */

/** What a statement allows or denies, as docs/design/identity/access.md names them. */
export type Action = "speak" | "view" | "direct" | "manage_members" | "manage_grants" | "delegate";
/** A unit, a server in it, or a room. Everything but the unit is in one other. */
export type Place = {
  id: string; kind: "unit" | "space" | "room"; name: string | null; parent: string | null; platform: string | null;
  /** The management actions that the one who asks holds there. */
  yours: Action[];
  /** Whether private messages with Nora are allowed or denied here: in the primary unit alone. */
  primary: boolean;
  room: RoomFacts | null;
};
export type RoomFacts = {
  /** Written in the settings file, found in its server, or registered from inside the room. */
  from: "file" | "found" | "room"; by: Person | null; at: string | null;
  /** How many people are in it; null when its list cannot be read, which is not the same as nobody. */
  members: number | null;
  /** Whether she takes in everything said there or only what is said to her, what she may use there, and whether she may say there where people are. */
  hears: "all" | "addressed"; tools: string[]; tells_where: boolean;
};
/** One statement that decides a verdict, and how it came to be held: somebody gave it, or a room's list did. */
export type Reason = {
  effect: "allow" | "deny"; place: string; to: "person" | "anyone";
  source: { kind: "given"; by: Person | null; at: string } | { kind: "list"; room: string };
};
/** What was decided for one action in one place, with every statement it rests on, nearest first. One nobody ever allowed is not there. */
export type Verdict = { place: string; action: Action; allowed: boolean; because: Reason[] };
export type Member = { person: Person; accounts: { platform: string; label: string | null }[]; suspended: boolean; verdicts: Verdict[] };
/** What anyone at all may do, known to Nora or not. */
export type Access = { members: Member[]; anyone: Verdict[] };
/** An account that was seen in a room and belongs to nobody Nora knows. */
export type SeenAccount = { id: string; platform: string; label: string; room: string; since: string };
/** What was changed, by whom and from where. No row ever says that two accounts are one person. */
export type Change = {
  id: string; at: string; by: Person | null; from: "portal" | "chat" | "host"; outcome: "complete" | "incomplete";
  kind: "register" | "allow" | "deny" | "retract_allow" | "retract_deny" | "register_room" | "remove_room" | "rename_room";
  person: Person | "anyone" | null; actions: Action[]; place: string | null; name: string | null;
};
export type ManageOp =
  | { kind: "register"; account: string; name: string }
  | { kind: "allow" | "deny" | "retract_allow" | "retract_deny"; person: string | "anyone"; actions: Action[]; place: string }
  | { kind: "rename_room"; place: string; name: string }
  | { kind: "remove_room"; place: string };
/** What became of an operation; one that is incomplete was done in part. `needs_proof` is the reason when the last proof is missing or too old, `platform` when the platform refused. `subject` is whom a registration made. */
export type Managed = { outcome: Act["outcome"] | "incomplete"; reason?: string; subject?: string };

/** The proposed calls, answered from the sample; with no network, or with Nora herself asked, none of them answers. */
export const proposed = new Proxy(sampleProposed, {
  get(calls, name: keyof typeof sampleProposed) {
    const away = async () => ({ outcome: "unavailable", when: new Date().toISOString(), payload: null });
    return demo.offline.get() || !sampled ? away : calls[name];
  },
});
