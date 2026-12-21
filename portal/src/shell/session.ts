// Who the page is showing things to. When that changes, nothing the last person saw, chose or wrote stays.
import type { QueryClient } from "@tanstack/react-query";
import { startView, view } from "../circle/moment";
import { talk } from "../conversation/state";
import { writtenBy } from "../conversation/unsent";
import { store } from "./store";

let here: string | null = null;
/** Counts the people this page has been shown to, so everything on it is built anew for each. */
export const turn = store(0);

function clear() {
  talk.about.set(null);
  view.set(startView);
}

/** The read of who is signed in answered. It runs before any screen learns of another person. */
export function present(person: string, client: QueryClient) {
  if (person === here) return;
  if (here !== null) {
    client.removeQueries({ predicate: (query) => query.queryKey[0] !== "me" });
    clear();
    turn.set(turn.get() + 1);
  }
  here = person;
  writtenBy(person);
}

export function signedOut(client: QueryClient) {
  here = null;
  writtenBy(null);
  client.clear();
  clear();
}
