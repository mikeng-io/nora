/** The words of one part of the panel. What English says, each language says, and nothing else. */
export const inEach = <K extends string>(words: { en: Record<K, string>; hant: Record<NoInfer<K>, string>; hans: Record<NoInfer<K>, string> }) => words;
