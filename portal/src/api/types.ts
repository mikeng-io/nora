// Client-side domain and envelope types shared across the portal, anchored to the generated OpenAPI contract.
import type { components } from "./contract.gen";

type Schemas = components["schemas"];
export type Read<T> = { outcome: Schemas["ReadOutcome"]; when: string; payload: T | null };
/** How somebody proves again that it is them: by signing in, or with the passkey or second factor that they set up. */
export type ProofStep = "sign_in" | "second_factor";
/** Each thing that can be shown for it, as Nora's sign-in steps name them. */
export type ProofWay = Schemas["sign_in.proof.request"]["kind"];
/** What became of an operation; one that is incomplete was done in part. `needs_proof` is the reason when the last proof is missing or too old; `atHost`, that whoever runs Nora has to set up the first one with them. */
export type Act = { outcome: "complete" | "incomplete" | "denied" | "rejected" | "unavailable"; reason?: string; step?: ProofStep; steps?: ProofWay[]; atHost?: true; /** When Nora answered, by her own clock. */ when?: string };

export type Person = { id: string; name: string };

/** What a portal message was asked about, carried as a reference and never as text. */
export type AskedAbout = Schemas["About"] & { label: string };

/** Longitude, then latitude. */
export type LngLat = [number, number];
/** A list, and whether all of it could be read. */
export type Whole<T> = { items: T[]; complete: boolean };
/** A place as Nora gives it, with its point as the map takes one. */
export type MapPlace = Schemas["PlaceItem"] & { at: LngLat };
/** Who is signed in, as Nora marks them. */
export type Me = { person: Person };
