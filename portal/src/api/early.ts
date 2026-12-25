// What the page asks before the app is there: who is signed in, and what the opened page shows (asker.js in the head of the built page).
import type { QueryKey } from "@tanstack/react-query";
import { unsent } from "../conversation/unsent";
import { attempt } from "../shell/store";

/** Nora's change notices, opened before what is shown was asked for: since when they come, and what they said until the app was there. */
export type Stream = { source: EventSource; opened: number; told: string[] };
/** `who` was last signed in on this device, and what they may see was asked for on that chance. `came` says when each answer did. */
type Asked = { who: string | null; at: number; turn: string | null; answers: Record<string, Promise<Response>>; came: Record<string, number>; stream: Stream | null };
const page = globalThis as { noraAsked?: Asked | undefined };
const ME = "/v1/management/identities?limit=1";
/** How old an answer may be, in ms. Whatever could have changed since then has it asked anew. */
const YOUNG = 10_000;

/** Whether nobody has signed in or out on this device since it was asked, and it was asked for the one of whom Nora has said that they are signed in. */
const sameTurn = (asked: Asked) => asked.turn === attempt(() => localStorage.getItem("nora/turn"), null);
const theirs = (asked: Asked) => sameTurn(asked) && asked.who !== null && asked.who === unsent.get().who;

/** Lets go of what no part of the page has asked for yet: all of it, or what came before a time. */
export function forgetEarly(until = Infinity) {
  const asked = page.noraAsked;
  for (const path of Object.keys(asked?.answers ?? {})) if (until === Infinity || asked!.came[path]! <= until) delete asked!.answers[path];
}

/** The answer to a question, once. What is anybody's own is given only once Nora has said that it is the one it was asked for who is signed in, and
    not where a notice came since. */
export function askedEarly({ method, url }: Pick<Request, "method" | "url">): Promise<Response> | null {
  const asked = page.noraAsked, path = url.slice(location.origin.length), answer = asked?.answers[path];
  if (!asked || !answer || method !== "GET" || !url.startsWith(location.origin)) return null;
  delete asked.answers[path];
  if (Date.now() - asked.at < YOUNG && (path === ME ? sameTurn(asked) : theirs(asked) && !asked.stream?.told.length)) return answer;
  forgetEarly();
  return null;
}

/** The notices that were opened before the app was there, once, and only where they are for who is signed in. */
export function earlyStream(): Stream | null {
  const asked = page.noraAsked, stream = asked?.stream;
  if (!asked || !stream) return null;
  asked.stream = null;
  if (theirs(asked) && stream.source.readyState !== EventSource.CLOSED) return stream;
  stream.source.close();
  return null;
}

/** The read that asks for a path. */
export function readOf(path: string): QueryKey {
  const { pathname, searchParams } = new URL(path, location.origin), [, , , what, id, part] = pathname.split("/").map(decodeURIComponent), of = (name: string) => searchParams.get(name);
  if (what === "threads") return id ? ["thread", id] : ["threads", of("unit"), ...(of("limit") ? ["all"] : [])];
  if (what === "documents") return ["documents", "list", "active", of("room")];
  if (what === "rooms") return part ? ["room-people", id] : id ? ["rooms", id] : of("person") ? ["rooms", "with", of("person")] : ["rooms"];
  if (what === "identities") return id ? ["people", id] : ["people"];
  return { claims: ["claims", of("unit")], drafts: ["draft", "newest"], places: ["map", "places"], positions: ["positions"] }[what!] ?? [path];
}

/** The reads that hold an answer which came before the notices did, and may be older than what they tell of. */
export function earlierThan(opened: number): QueryKey[] {
  const came = page.noraAsked?.came ?? {};
  return Object.keys(came).filter((path) => path !== ME && came[path]! <= opened).map(readOf);
}
