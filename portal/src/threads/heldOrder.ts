/** The order a list is shown in, and how many of its pages that was made of. */
export type Order = { ids: string[]; pages: number };

/**
 * The order a list is shown in while new answers arrive. What the person may no longer see goes at once,
 * and a page they asked for comes at the end, where they look. Anything else that is new, or a new order,
 * waits until they ask for it, unless nothing would be left to look at.
 */
export function holdOrder(held: Order | null, pages: string[][]): { shown: string[]; waiting: boolean } {
  const incoming = [...new Set(pages.flat())];
  if (held === null) return { shown: incoming, waiting: false };
  const kept = held.ids.filter((id) => incoming.includes(id));
  const shown = [...new Set([...kept, ...pages.slice(held.pages).flat()])];
  const added = incoming.some((id) => !shown.includes(id));
  // A thread that Nora revises comes under a new id, so one that goes as another comes may be the same one. It is not kept from sight.
  if (!shown.length || (added && kept.length < held.ids.length)) return { shown: incoming, waiting: false };
  const known = new Set(shown);
  return { shown, waiting: added || !incoming.filter((id) => known.has(id)).every((id, i) => id === shown[i]) };
}
