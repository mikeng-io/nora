/** The order a list is shown in, and how many of its pages that was made of. */
export type Order = { ids: string[]; pages: number };

/** The order a list is shown in while new answers arrive, so that no row moves under a hand. What may no longer be seen goes at once,
    and what is new takes its place: a thread that Nora revises comes back under a new id. A page that was asked for comes at the end.
    Any other difference waits until they ask for it, unless nothing would be left to look at. */
export function holdOrder(held: Order | null, pages: string[][]): { shown: string[]; waiting: boolean } {
  const incoming = [...new Set(pages.flat())];
  if (held === null) return { shown: incoming, waiting: false };
  const present = new Set(incoming), known = new Set(held.ids);
  const newcomers = [...new Set(pages.slice(0, held.pages).flat())].filter((id) => !known.has(id));
  const kept = held.ids.flatMap((id) => (present.has(id) ? id : newcomers.shift() ?? []));
  const shown = [...new Set([...kept, ...pages.slice(held.pages).flat()])];
  if (!shown.length) return { shown: incoming, waiting: false };
  return { shown, waiting: shown.join("\n") !== incoming.join("\n") };
}
