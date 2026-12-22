import { en } from "./en";

export type MessageKey = keyof typeof en;
type PluralKey = MessageKey extends infer K ? (K extends `${infer B}.other` ? B : never) : never;

/** The one language shipped so far; another is a second catalogue with the same keys. */
export const locale = "en";
const messages: Record<MessageKey, string> = en;
const plurals = new Intl.PluralRules(locale);

/** A message in the reader's language, with `{name}` filled from `vars`. */
export function t(key: MessageKey, vars?: Record<string, string | number>): string {
  const text = messages[key];
  return vars ? text.replace(/\{(\w+)\}/g, (all, name: string) => String(vars[name] ?? all)) : text;
}

/** A message that changes with a count, from its `.one` and `.other` forms. */
export function tn(key: PluralKey, count: number, vars?: Record<string, string | number>): string {
  const form = plurals.select(count) === "one" ? "one" : "other";
  return t(`${key}.${form}` as MessageKey, { count, ...vars });
}
