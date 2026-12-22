/**
 * The order a list is shown in while new answers arrive. Something the person may no
 * longer see goes at once; a new item or a new order waits until they ask for it.
 */
export function holdOrder(held: string[] | null, incoming: string[]): { shown: string[]; waiting: boolean } {
  if (held === null) return { shown: incoming, waiting: false };
  const present = new Set(incoming);
  const kept = held.filter((id) => present.has(id));
  const keptSet = new Set(kept);
  const sameOrder = incoming.filter((id) => keptSet.has(id)).every((id, i) => id === kept[i]);
  const added = incoming.some((id) => !keptSet.has(id));
  return { shown: kept, waiting: added || !sameOrder };
}
