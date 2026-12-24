// What a note Nora wrote is called where people see it at a glance.
import type { Schemas } from "../api/client";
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

type Noted = { short_name: string | null; text: string | null };
/** Its short name, and until it has one the first clause of the note; null where Nora withholds both. */
export const called = ({ short_name, text }: Noted): string | null => short_name ?? (text ? firstClause(text) : null);
/** Whether a note tells more than the name it stands under. */
export const saysMore = (note: string | null, name: string): boolean => !!note && note.replace(LAST, "") !== name;
/** What a thread is called wherever it is named. */
export const threadName = (thread: Pick<Schemas["ThreadItem"], "short_name" | "text">): string => called(thread) ?? t("threads.untitled");

/** So many rooms name a group; the rest are only counted. */
const ROOMS = 2;
/** What a group is called: it has no name of its own, so its first rooms, and how many more there are. */
export function groupName({ rooms }: Pick<Unit, "rooms">): string {
  const more = rooms.length - ROOMS;
  return more > 0 ? t("threads.group", { rooms: listed(rooms.slice(0, ROOMS)), more }) : listed(rooms);
}
