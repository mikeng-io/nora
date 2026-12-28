import { speaker } from "../../i18n";
import { en } from "./en";
import { hans } from "./zh-Hans";
import { hant } from "./zh-Hant";

export type Word = keyof typeof en;
export type Said = Record<Word, string>;
type Counted = Word extends infer K ? (K extends `${infer B}.other` ? B : never) : never;

/** A word of the control panel in the reader's language. */
export const p = speaker<Word>({ en, "zh-Hant-HK": hant, "zh-Hans": hans });
/** One that changes with a count. English alone has two forms, and Chinese says both alike. */
export const pn = (key: Counted, count: number, more: Record<string, string | number> = {}) => p(`${key}.${count === 1 ? "one" : "other"}` as Word, { count, ...more });
