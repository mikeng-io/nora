// How something stands, as a mark and its word. Every page of the app has it from here, so one fault can't have two words.
import { Check, CircleDashed, CircleQuestionMark, Timer, TriangleAlert, X, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { s } from "./said";
import { working, type HealthPart, type Stand } from "./vitals";

export type Mood = "ok" | "bad" | "soft";
/** How something is, by a mark and a word and never by its colour alone. */
export function Is({ mood, mark: Mark = mood === "ok" ? Check : mood === "bad" ? TriangleAlert : CircleDashed, children }: { mood: Mood; mark?: LucideIcon; children: ReactNode }) {
  return <span className={mood === "ok" ? "st sent" : mood === "bad" ? "st refused" : "st soft"}><Mark aria-hidden="true" />{children}</span>;
}

/** The mark of each. Red is only what somebody has to look at. */
export const MARKS: Record<Stand, [Mood, LucideIcon]> = { works: ["ok", Check], slow: ["soft", Timer], needs_you: ["bad", TriangleAlert], down: ["bad", X], off: ["soft", CircleDashed], unchecked: ["soft", CircleQuestionMark] };
export const word = (stand: Stand) => s(`is.${stand}`);
/** `children`: what is said in place of the word alone, such as for how long. It begins with the word. */
export function As({ stand, children }: { stand: Stand; children?: ReactNode }) { const [mood, mark] = MARKS[stand]; return <Is mood={mood} mark={mark}>{children ?? word(stand)}</Is>; }

/** How many of her parts work, in the same words wherever it is said. `full`: as a sentence among others. */
export const howMany = (parts: HealthPart[], full = false) => s(full ? "work.full" : "work", working(parts));
