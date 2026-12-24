// What a note Nora wrote is called where people see it at a glance.
import { listed, t } from "../i18n";
import type { Unit } from "./data";

/** A line of a list holds about so much; a Chinese character is as wide as two others. */
const LONGEST = 72, SHORTEST = 12;
const wide = /[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]/;
const width = (text: string) => [...text].reduce((sum, c) => sum + (wide.test(c) ? 2 : 1), 0);
/** Where a clause ends. A colon in a time and a point in a number are none, for no gap follows them. */
const ENDS = /[.!?;:,](?=\s)|[。！？；：，]|\s(?=[–—(-](?:\s|\S))|(?=（)/g;

const LAST = /[\s.,;:。，；：]+$/;

/** The first clause of a note, whole where it fits on a line and else cut between two words. */
export function firstClause(note: string): string {
  const text = note.replace(/\s+/g, " ").trim();
  let end = text.length;
  for (const at of text.matchAll(ENDS)) if (width(text.slice(0, at.index)) >= SHORTEST) { end = at.index; break; }
  const clause = text.slice(0, end).replace(LAST, "");
  if (width(clause) <= LONGEST) return clause;
  let cut = "", taken = 0;
  for (const c of clause) { taken += wide.test(c) ? 2 : 1; if (taken >= LONGEST) break; cut += c; }
  const gap = cut.lastIndexOf(" ");
  return `${(gap > cut.length / 2 ? cut.slice(0, gap) : cut).replace(/[\s,;:，；：]+$/, "")}…`;
}

export type Noted = { title?: string | null; summary?: string | null; text: string | null };
/** Its title, and until it has one the first clause of what it says now or of the whole note; null where Nora withholds them all.
    Every page names a belief, a plan and a thread by this. */
export const called = ({ title, summary, text }: Noted): string | null => title ?? ((summary || text) ? firstClause((summary || text)!) : null);
/** Whether a note tells more than the name it stands under. */
const saysMore = (note: string | null | undefined, name: string): note is string => !!note && note.replace(LAST, "") !== name.replace(LAST, "");
/** What a note says beyond its name: what holds now, then the whole of it, neither of them twice. */
export const beyond = ({ summary, text }: Noted, name: string): string[] =>
  [summary, summary && !saysMore(text, summary) ? null : text].filter((said) => saysMore(said, name));
/** What a thread is called wherever it is named. */
export const threadName = (thread: Noted): string => called(thread) ?? t("threads.untitled");

/** So many rooms name a group; the rest are only counted. */
const ROOMS = 2;
/** What a group is called: it has no name of its own, so its first rooms, and how many more there are. */
export function groupName({ rooms }: Pick<Unit, "rooms">): string {
  const more = rooms.length - ROOMS;
  return more > 0 ? t("threads.group", { rooms: listed(rooms.slice(0, ROOMS)), more }) : listed(rooms);
}
