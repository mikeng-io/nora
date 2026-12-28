import { auditLog } from "./audit-log";
import { behaviour } from "./behaviour";
import { connections } from "./connections";
import { health } from "./health";
import { saying } from "./in-each";
import { instance } from "./instance";
import { overview } from "./overview";
import { people } from "./people";
import { rooms } from "./rooms";
import { setUp } from "./set-up";
import { shared } from "./shared";
import { usage } from "./usage";

/** The words of the control panel alone, a file for each part. They are loaded with it, for most people never open it. */
export const PARTS = [shared, overview, people, rooms, connections, behaviour, auditLog, usage, health, instance, setUp] as const;
type Part = (typeof PARTS)[number];
export type Word = Part extends infer P ? (P extends { en: Record<infer K, string> } ? K : never) : never;
export type Said = Record<Word, string>;
const all = (language: keyof Part) => Object.assign({}, ...PARTS.map((words) => words[language])) as Said;
export const en = all("en"), hant = all("hant"), hans = all("hans");

/** A word of the control panel in the reader's language, and one that changes with a count. */
export const { p, pn } = saying<Word>({ en, hant, hans });
