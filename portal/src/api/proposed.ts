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

/** Which step a running pass is at, in plain words; never its content. */

/* What lies on the map and has no route yet, each a read of its own (docs/design/web/map.md). */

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
/** How a person chose to be drawn, for everyone who may see them. What they left open their id decides. */
export type Look = { hue: number | null; shape: string | null; eyes: string | null; mouth: string | null };

/** Who is signed in, which Nora says, and whether they are the operator, which she does not say yet. */
export type Me = { person: Person; operator: boolean };

/** An app that acts for its person. Its name is its own claim; `kinds` are the operations it may submit, null every one its person may; `current` is the one that asks. */
export type ClientGrant = { id: string; claimed_name: string; kinds: string[] | null; approved_at: string; current: boolean };
export type Passkey = { id: string; label: string; added_at: string };
export type Choices = { social_reading: boolean };

/* What nobody can ask of Nora yet in Manage: changing any of it. */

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
