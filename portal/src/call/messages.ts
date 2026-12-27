// What the page and Nora tell each other while a call lasts, typed by the contract (/v1/voice/calls).
import type { Schemas } from "../api/client";
import { attempt } from "../shell/store";

export type FromPage = Schemas["calls.from_page"];
export type ToPage = Schemas["calls.to_page"];
export type Offer = Schemas["CallOfferItem"];
export type Reason = Extract<ToPage, { type: "ended" }>["reason"];
export type Outcome = Extract<ToPage, { type: "looked" }>["outcome"];

/** Samples a second of her sound, 16 bits each. The microphone's rate is in tap.js. */
export const HER_RATE = 24_000;
/** The longest picture she takes, as base64 says it. */
export const LONGEST_PICTURE = 400_000;

/** Null for what cannot be read, which nothing may rest on. */
export const parsed = (data: string): ToPage | null => attempt(() => JSON.parse(data) as ToPage | null, null);
