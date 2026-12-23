// A reader's ticks, kept in this browser by what each line says. So a list that gains a line,
// or has one reworded, keeps every other tick.
import { checklistKey, hashText, readTicks } from "../../../app/src/components/documents/checklist-state";

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

/** What each line is kept as. The same words a second time are another line. */
export function lineKeys(texts: string[]): string[] {
  const seen = new Map<string, number>();
  return texts.map((text) => {
    const nth = seen.get(text) ?? 0;
    seen.set(text, nth + 1);
    return `${hashText(text)}.${nth}`;
  });
}

/** The ticked lines of the list with this title, also those it no longer has. */
export function readLines(store: Store | null | undefined, id: string | null, title: string | undefined, texts: string[]): Set<string> {
  try {
    const raw = store?.getItem(keyOf(id, title));
    const kept: unknown = raw ? JSON.parse(raw) : [];
    const ticked = new Set(Array.isArray(kept) ? kept.filter((k) => typeof k === "string") : []);
    // Ticks were once kept by position, apart for each list. Each takes its own over once.
    const before = checklistKey(id, title, texts);
    const old = readTicks(store, before, texts.length);
    if (old.length) {
      const keys = lineKeys(texts);
      for (const i of old) ticked.add(keys[i]!);
      if (writeLines(store, id, title, ticked)) store!.removeItem(before);
    }
    return ticked;
  } catch {
    return new Set();
  }
}

/** False when the device refused to keep them. */
export function writeLines(store: Store | null | undefined, id: string | null, title: string | undefined, ticked: Set<string>): boolean {
  try {
    if (!store) return false;
    if (ticked.size) store.setItem(keyOf(id, title), JSON.stringify([...ticked]));
    else store.removeItem(keyOf(id, title));
    return true;
  } catch {
    return false;
  }
}

const keyOf = (id: string | null, title: string | undefined) => `nora:ticks:${id ?? ""}:${hashText(title ?? "")}`;
