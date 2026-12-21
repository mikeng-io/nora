// What the screens need that Nora's API does not serve yet, typed as the screens use it.
// It is a proposal for the API, answered from the sample until a route exists: when one
// merges, the screen moves to the generated types and its entry here goes.
import { sampleProposed } from "./sample/proposed";

export type Outcome = "ok" | "nothing_found" | "unavailable";
export type Read<T> = { outcome: Outcome; when: string; payload: T | null };
export type Act = { outcome: "complete" | "denied" | "rejected" | "unavailable"; reason?: string };

export type Person = { id: string; name: string };

/** What a portal message was asked about, carried as a reference and never as text. */
export type AskedAbout = { kind: "thread" | "person" | "place" | "document" | "row"; id: string; label: string };

/** A card names records and offers; it never names an operation of its own. */
export type Card =
  | { kind: "compare"; columns: string[]; rows: { label: string; values: string[] }[]; offer: string | null; thread: string | null }
  | { kind: "draft"; id: string; room: string; text: string; sent: boolean };

/** One line of the person's portal room. */
export type PortalLine = {
  id: string;
  from: "person" | "nora";
  text: string;
  at: string;
  about: AskedAbout | null;
  card: Card | null;
};

/** Which step a running pass is at, in plain words; never its content. */
export type Progress = { step: "reading" | "looking" | "drafting" | "writing" } | null;

export type Offer = {
  id: string;
  thread: string;
  question: string;
  room: string;
  open_until: string | null;
  mine: string | null;
  options: { id: string; label: string; detail: string; picked_by: Person[] }[];
};

/** What a thread needs beyond the thread read: where it is said, an open offer, and whether the viewer may stop it. */
export type ThreadExtra = { thread: string; room: string | null; offer: string | null; stoppable: boolean; stopped: boolean };

/** Who is signed in, and whether Manage is theirs to see. */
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

/** The proposed calls, answered from the sample. */
export const proposed = sampleProposed;
