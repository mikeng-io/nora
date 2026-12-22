// Who the page is showing things to. When that changes, nothing the last person saw, chose or wrote stays.
import type { QueryClient } from "@tanstack/react-query";
import { startView, view } from "../circle/moment";
import { talk } from "../conversation/state";
import { writtenBy } from "../conversation/unsent";
import { attempt, store } from "./store";

/** Who was signed in here last. Signing out forgets it, and so does the page where one signs in. */
const LAST = "nora/last";
let here: string | null = null;
/** Counts the people this page has been shown to, so everything on it is built anew for each. */
export const turn = store(0);

function leave() {
  talk.about.set(null);
  view.set(startView);
  turn.set(turn.get() + 1);
}

/** The read of who is signed in answered. It runs before any screen learns of another person. */
export function present(person: string, client: QueryClient) {
  attempt(() => localStorage.setItem(LAST, person), undefined);
  if (person === here) return;
  if (here !== null) {
    client.removeQueries({ predicate: (query) => query.queryKey[0] !== "me" });
    leave();
  }
  here = person;
  writtenBy(person);
}

/** Nora cannot be asked who is signed in: it is whoever was here last, since no one has signed in since. */
export function recall() {
  if (here !== null) return;
  here = attempt(() => localStorage.getItem(LAST), null);
  writtenBy(here);
}

function nobody(client: QueryClient) {
  here = null;
  writtenBy(null);
  client.clear();
  leave();
}

export function signedOut(client: QueryClient) {
  attempt(() => localStorage.removeItem(LAST), undefined);
  nobody(client);
}

/** Someone signed out or in on another page of this device: this one asks again who is here. */
export function followOthers(client: QueryClient): () => void {
  const on = (e: StorageEvent) => { if (e.key === LAST && here !== null && e.newValue !== here) nobody(client); };
  addEventListener("storage", on);
  return () => removeEventListener("storage", on);
}
