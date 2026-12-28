import { speaker } from "../../i18n";

type InEach<K extends string> = { en: Record<K, string>; hant: Record<K, string>; hans: Record<K, string> };
/** The words of one part of the panel. What English says, each language says, and nothing else. */
export const inEach = <K extends string>(words: { en: Record<K, string>; hant: Record<NoInfer<K>, string>; hans: Record<NoInfer<K>, string> }): InEach<K> => words;

type Counted<K> = K extends `${infer B}.other` ? B : never;
/** Says such words in the reader's language. `pn` says one that changes with a count: English alone has two forms, and Chinese says both alike. */
export function saying<K extends string>({ en, hant, hans }: InEach<K>) {
  const p = speaker<K>({ en, "zh-Hant-HK": hant, "zh-Hans": hans });
  return { p, pn: (key: Counted<K>, count: number, more: Record<string, string | number> = {}) => p(`${key}.${count === 1 ? "one" : "other"}` as K, { count, ...more }) };
}
