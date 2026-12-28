import { attempt, store } from "../shell/store";
import { en } from "./en";

export type MessageKey = keyof typeof en;
type PluralKey = MessageKey extends infer K ? (K extends `${infer B}.other` ? B : never) : never;
/** Every message in one more language. Chinese says one and many alike, so it has no `.one`. */
export type Catalogue = Record<Exclude<MessageKey, `${string}.one`>, string>;

/** The languages by the tag the browser knows them by, each called what its readers call it. */
export const LANGUAGES = { en: "English", "zh-Hant-HK": "繁體中文", "zh-Hans": "简体中文" };
export type Language = keyof typeof LANGUAGES;
type Words = Partial<Record<MessageKey, string>>;
/** The words of each language that is here. English is always, for whatever another has none for; the others come when they are spoken. */
const WORDS: Partial<Record<Language, Words>> = { en };
const COME: Partial<Record<Language, () => Promise<Words>>> = { "zh-Hant-HK": () => import("./zh-Hant").then((m) => m.hant), "zh-Hans": () => import("./zh-Hans").then((m) => m.hans) };
/** Has the words of a language here. Without them, as when they cannot be fetched, English stands in. */
export const learn = async (of: Language): Promise<void> => { try { WORDS[of] ??= await COME[of]?.(); } catch { /* it is asked again the next time */ } };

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
addEventListener("storage", (e) => { if (e.key === KEY || e.key === null) speak(chosen()); });

const tell = () => { document.documentElement.lang = language.get(); };
language.subscribe(tell);
tell();

let asked = 0;
/** Speaks a language, at once where its words are here. While they come the page goes on in the one before; of two that are asked for the last one counts. */
function speak(next: Language) {
  const mine = ++asked;
  if (WORDS[next]) language.set(next);
  else void learn(next).then(() => { if (mine === asked) language.set(next); });
}
export function setLanguage(next: Language) {
  attempt(() => localStorage.setItem(KEY, next), undefined);
  speak(next);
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

type Vars = Record<string, string | number>;
const filled = (text: string, vars?: Vars) => (vars ? text.replace(/\{(\w+)\}/g, (all, name: string) => String(vars[name] ?? all)) : text);

/** The words of a part that is loaded by itself, such as the control panel, said as `t` says those of every page. */
export const speaker = <K extends string>(words: Record<Language, Record<K, string>>) => (key: K, vars?: Vars): string => filled(words[language.get()][key], vars);

/** A message in the reader's language, with `{name}` filled from `vars`. */
export function t(key: MessageKey, vars?: Vars): string {
  return filled(WORDS[language.get()]?.[key] ?? en[key], vars);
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
