// What the screens need that Nora's API does not serve yet, typed as the screens use it.
// It is a proposal for the API, answered from the sample until a route exists: when one
// merges, the screen moves to the generated types and its entry here goes.
import { demo, sampled } from "./demo";
import { sampleProposed } from "./sample/proposed";

export { soundOf } from "./sample/music";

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

/* What Nora recorded about her own parts (docs/design/web/status.md), proposed as `GET /v1/system/health` and
   `/v1/system/health/{id}/interruptions?since=` for whoever holds a management action. */

export type PartState = "ok" | "degraded" | "unavailable" | "unknown";
/** Why, where that is known. */
export type Reason = "signed_out" | "reconnecting" | "not_answering" | "behind" | "refused";
/** One part that is switched on: `platform.signal`, `positions`, `model`. */
export type HealthPart = {
  id: string; state: PartState; reason: Reason | null; since: string | null;
  /** When it last carried something. A quiet one is well. */
  last_event_at: string | null;
  recorded_since: string | null;
};
/** A stretch that was not well, or not known, newest first. What is not listed was well, from the first record on. */
export type Interruption = { state: Exclude<PartState, "ok">; reason: Reason | null; from: string; until: string | null };

/* What whoever looks after something reads there (docs/design/web/manage.md), in the shape of `GET /v1/management/resources`
   and `/statements?resource=`, which are on their way to master. They hold statements and never a verdict. */

/** What a statement allows or denies, as docs/design/identity/access.md names them. */
export type Action = "speak" | "view" | "direct" | "manage_members" | "manage_grants" | "delegate";
/** One place that the one who asks manages, with the management actions they hold there. One whose parent is not theirs has none, so there may be several tops. */
export type Place = {
  id: string; kind: "workspace" | "unit" | "space" | "room"; name?: string | null; parent: string | null; platform?: string | null;
  actions: ("delegate" | "manage_grants" | "manage_members")[];
  /** Named in the settings file, or found in its server. A retired one is no longer there and keeps its statements. */
  origin: "declared" | "discovered"; retired: boolean;
  /** Of a server, whether its rooms could be listed. */
  listing?: "complete" | "unavailable" | null; settings?: RoomSettings | null;
  /** Of a unit, whether it is the one where private messages are allowed. */
  primary?: boolean | null;
};
/** Whether the one who asks may read there who may talk and look. Who looks after it is read only with `delegate`. */
export const readable = (place: Place) => place.actions.some((action) => action !== "manage_members");
/** What Nora does in a room: takes in what is not said to her, says where people are, is where she writes from for the unit and does so unasked, and hears its server's voice channels. */
export type RoomSettings = { purpose?: string | null; ambient: boolean; tools: string[]; location_disclosure: boolean; home_room: boolean; proactive: boolean; voice: boolean };
/** Somebody's own act or a member list, which names whose it is only where the one who asks manages that. */
export type Source = { kind: "authored" | "member_list"; resource?: string | null };
export type StatementItem = { subject: { id: string; name?: string | null } | "anyone"; action: Action; effect: "allow" | "deny"; sources: Source[]; since: string; in_force: boolean };
/** One statement with the place it stands on. It stands while any of its sources holds it; one that is not in force is written and has no effect yet, or none any more. */
export type Statement = StatementItem & { place: string };

/* What nobody can ask of Nora yet: who is in reach, and changing any of it. */

/** Somebody in reach, with their accounts there by label, never by a full number or handle. `ready` is whether they can prove themselves as whoever looks after a place must. Null is what is not known. */
export type Managed = { person: Person; suspended: boolean | null; ready: boolean | null; accounts: { platform: string; label: string | null }[] };
export type ManageOp = { kind: "allow" | "deny" | "retract_allow" | "retract_deny"; subject: string | "anyone"; actions: Action[]; place: string };
/** What became of an operation; one that is incomplete was done in part. `needs_proof` is the reason when the last proof is missing or too old. `still` is what is allowed after a statement was taken back. */
export type Done = { outcome: Act["outcome"] | "incomplete"; reason?: string; still?: Action[] };

/* `GET /v1/graph/holdings` answers the rows of one unit, newest first and without their words (docs/design/web/graph.md).
   With `ids`, at most 50, it answers those rows with their words; `/{id}` is one of them with its thread. A row that may
   not be seen is missing, like one that never was. */

type Named = { id: string; name: string };
export type HoldingKind = "item" | "aggregate" | "claim" | "intention";
export type HoldingForm =
  | "message" | "photo" | "reaction" | "edit" | "removal" | "page" | "post" | "activity" | "notice" | "movement"
  | "exchange" | "session" | "count" | "object" | "stay" | "trip" | "place" | "together" | "outing"
  | "fact" | "trait" | "guess" | "situation"
  | "achieve" | "maintain";
/** Every line runs from the row that needs it to the row it needs, which may lie outside the stretch that was asked for. One to a row the reader may not see is not there. */
export type HoldingLine = { type: "cites" | "draws_on" | "rests_on" | "serves" | "closed_by"; to: string };
export type Holding = {
  id: string; kind: HoldingKind; form: HoldingForm;
  /** When it happened or was decided. */
  at: string;
  /** Who said or did an item, one of `people` or `nora`, and null for what came from outside; whom any row concerns; and the room it is from, null for a direct one. */
  by: string | null; people: Named[]; room: Named | null;
  /** Her sentence, or the words that were said. Null in a list means that they were not sent; when they were asked for, that they stay in a direct room. */
  text: string | null;
  /** A belief is current, disputed by somebody it is not about, or settled once what it was about is over. One that is retired, or
      that the person it is about disputes, never comes. What she means to do is open or ended. */
  state: "current" | "disputed" | "settled" | "open" | "ended" | null;
  /** How a belief was reached and how strongly it is held. */
  reasoning: "told" | "deduced" | "induced" | "abduced" | null; confidence: "low" | "medium" | "high" | null;
  /** When it is due, and when and how it ended, where that is known. */
  due_at: string | null; ended_at: string | null; ending: "achieved" | "dropped" | "leaked" | "ceased" | "unknown" | null;
  lines: HoldingLine[];
};
/** One row alone, with the unit it is of and the address of its thread where it has one. */
export type HoldingWhole = Holding & { unit: string; thread: string | null };
/** A page may hold fewer rows than it was asked for. */
export type Holdings = { items: Holding[]; order: "newest"; complete: boolean; next_cursor: string | null };
/** A stretch of time, from `since` and up to but without `until`, or whatever is still open, however old. */
export type HoldingsAsked = { unit: string; cursor: string | null; limit: number } & ({ since: string; until?: string } | { open: true });

/** The proposed calls, answered from the sample; with no network, or with Nora herself asked, none of them answers. */
export const proposed = new Proxy(sampleProposed, {
  get(calls, name: keyof typeof sampleProposed) {
    const away = async () => ({ outcome: "unavailable", when: new Date().toISOString(), payload: null });
    return demo.offline.get() || !sampled ? away : calls[name];
  },
});
