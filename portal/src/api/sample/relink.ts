import type { Schemas } from "../client";
import { announce, sampleState } from "./state";
import { ok } from "./common";

type Item = Schemas["RelinkItem"];
const text = new TextEncoder(), P256 = { name: "ECDH", namedCurve: "P-256" };
const inUrl = (raw: Uint8Array) => btoa(String.fromCharCode(...raw)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const ofUrl = (word: string) => Uint8Array.from(atob(word.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
/** Squares that no app reads. */
export const codeRows = (turn: number) => Array.from({ length: 57 }, (_, y) => Array.from({ length: 57 }, (_, x) => ((x * 7919 + y * 104_729 + ((x * y + turn) % 13) * 31) % 7 < 3 ? "1" : "0")).join(""));

/** Closes a code for one browser, as Nora does. */
export async function seal(code: string[], { id, key }: { id: string; key: string }) {
  const theirs = await crypto.subtle.importKey("raw", ofUrl(key), P256, false, []), ours = await crypto.subtle.generateKey(P256, true, ["deriveBits"]);
  const shared = await crypto.subtle.importKey("raw", await crypto.subtle.deriveBits({ name: "ECDH", public: theirs }, ours.privateKey, 256), "HKDF", false, ["deriveKey"]);
  const lock = await crypto.subtle.deriveKey({ name: "HKDF", hash: "SHA-256", salt: new Uint8Array(), info: text.encode(id) }, shared, { name: "AES-GCM", length: 256 }, false, ["encrypt"]);
  const nonce = crypto.getRandomValues(new Uint8Array(12)), closed = await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce }, lock, text.encode(JSON.stringify(code)));
  return inUrl(new Uint8Array([...new Uint8Array(await crypto.subtle.exportKey("raw", ours.publicKey)), ...nonce, ...new Uint8Array(closed)]));
}

const told = (id: string, outcome: Item["outcome"], more: Partial<Item> = {}): Item => ({ id, kind: "relink", subject: "whatsapp", outcome, state: null, reason: null, sealed: null, recorded_at: new Date().toISOString(), ...more });

export function askRelink({ id, key }: { id: string; key: string }) {
  sampleState.relink = { id, key, looks: 0, ends: sampleState.relink?.ends ?? "linked" };
  return { ...ok(told(id, "pending", { state: "asked" })), outcome: "pending" as const };
}

/** One look of the page: the code comes with the second, and somebody has scanned it by the twelfth. */
export async function lookRelink(id: string) {
  const on = sampleState.relink;
  if (on?.id !== id) return null;
  const { looks, ends } = on;
  on.looks += 1;
  if (looks < 1) return ok(told(id, "pending", { state: "asked" }));
  if (looks < 11) return ok(told(id, "pending", { state: "showing", sealed: await seal(codeRows(looks >> 2), on) }));
  if (looks < 12) return ok(told(id, "pending", { state: "joining" }));
  if (ends === "linked" && !sampleState.linkedAgain) { sampleState.linkedAgain = true; announce("manage"); }
  return ok(ends === "linked" ? told(id, "complete") : told(id, "rejected", { reason: ends as Item["reason"] }));
}
