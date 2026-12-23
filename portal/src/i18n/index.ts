import { attempt, store } from "../shell/store";
import { en } from "./en";
import { hans } from "./zh-Hans";
import { hant } from "./zh-Hant";

export type MessageKey = keyof typeof en;
type PluralKey = MessageKey extends infer K ? (K extends `${infer B}.other` ? B : never) : never;
/** Every message in one more language. Chinese says one and many alike, so it has no `.one`. */
export type Catalogue = Record<Exclude<MessageKey, `${string}.one`>, string>;

/** The languages by the tag the browser knows them by, each called what its readers call it. */
export const LANGUAGES = { en: "English", "zh-Hant-HK": "繁體中文", "zh-Hans": "简体中文" };
export type Language = keyof typeof LANGUAGES;
const WORDS: Record<Language, Partial<Record<MessageKey, string>>> = { en, "zh-Hant-HK": hant, "zh-Hans": hans };

const KEY = "nora.language";

/** The first language the device asks for that the portal speaks. */
export function spoken(asked: readonly string[]): Language {
  for (const tag of asked) {
    const known = attempt(() => new Intl.Locale(tag).maximize(), null);
    if (known?.language === "en") return "en";
    if (known?.language === "zh" || known?.language === "yue") return known.script === "Hans" ? "zh-Hans" : "zh-Hant-HK";
  }
  return "en";
}

const chosen = () => {
  const kept = attempt(() => localStorage.getItem(KEY), null);
  return (Object.keys(LANGUAGES) as Language[]).find((l) => l === kept) ?? spoken(navigator.languages);
};
/** The language chosen on this device, or until then the device's own. */
export const language = store(chosen());
// Every open page of the device follows the choice made on one.
addEventListener("storage", (e) => { if (e.key === KEY || e.key === null) language.set(chosen()); });

const tell = () => { document.documentElement.lang = language.get(); };
language.subscribe(tell);
tell();

export function setLanguage(next: Language) {
  attempt(() => localStorage.setItem(KEY, next), undefined);
  language.set(next);
}

/** What writes dates, numbers or names, made once for each language it is asked in. */
export function inLanguage<T>(make: (language: Language) => T): () => T {
  const made = new Map<Language, T>();
  return () => {
    const now = language.get();
    if (!made.has(now)) made.set(now, make(now));
    return made.get(now)!;
  };
}

const plurals = inLanguage((l) => new Intl.PluralRules(l));

/** A message in the reader's language, with `{name}` filled from `vars`. */
export function t(key: MessageKey, vars?: Record<string, string | number>): string {
  const text = WORDS[language.get()][key] ?? en[key];
  return vars ? text.replace(/\{(\w+)\}/g, (all, name: string) => String(vars[name] ?? all)) : text;
}

/** A message that changes with a count, from its `.one` and `.other` forms. */
export function tn(key: PluralKey, count: number, vars?: Record<string, string | number>): string {
  const form = plurals().select(count) === "one" ? "one" : "other";
  return t(`${key}.${form}` as MessageKey, { count, ...vars });
}

/** Things of one kind, one after another: "Kiln Street, Harbour Lane". */
export const listed = (names: string[]) => names.join(t("join.list"));
/** What is known about one thing, one after another, without what is not: "Theo, 14:05". */
export const parts = (all: (string | null | undefined | false)[]) => all.filter(Boolean).join(t("join.parts"));
