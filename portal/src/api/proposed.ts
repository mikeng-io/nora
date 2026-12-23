// What the screens need that Nora's API does not serve yet, typed as the screens use it.
// It is a proposal for the API, answered from the sample until a route exists: when one
// merges, the screen moves to the generated types and its entry here goes.
import { answered, demo, sampled } from "./demo";
import type { components } from "./contract.gen";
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
/** A place as Nora gives it, with its point as the map takes one. */
export type MapPlace = components["schemas"]["PlaceItem"] & { at: LngLat };
/** Who is signed in, which Nora says, and whether they are the operator, which she does not say yet. */
export type Me = { person: Person; operator: boolean };

export type Passkey = { id: string; label: string; added_at: string };
export type Choices = { social_reading: boolean };

export type Done = Act;

/** The proposed calls, answered from the sample; with no network, or with Nora herself asked, none of them answers. */
export const proposed = new Proxy(sampleProposed, {
  get(calls, name: keyof typeof sampleProposed) {
    const away = async () => ({ outcome: "unavailable", when: new Date().toISOString(), payload: null });
    return demo.offline.get() || !sampled ? away : (...asked: unknown[]) => answered(() => (calls[name] as (...asked: unknown[]) => unknown)(...asked));
  },
});
