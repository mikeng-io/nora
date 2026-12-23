// A reader's ticks, kept in this browser by where the list stands and what each line says. So a
// list that gains a line, or has one reworded, keeps every other tick.
import { hashText, readTicks } from "../../../app/src/components/documents/checklist-state";
import type { Node, Props, Root } from "./blocks";

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

/** Which list of its document or card this is, and whether no other one there has its title and words. */
export type Kept = { at: string; alone: boolean };

type Row = Extract<Props<"List">, { rows: unknown }>["rows"][number];

/** All that a reader sees of a line, so that nothing which tells two apart can be left out: who it is for, a note,
 * its group and whatever else it holds. A line that holds only its words is its words. */
export function lineText({ title, tick: _, ...more }: Row, group: { title: string; note?: string | undefined }): string {
  const said = Object.values(more).some((v) => v !== undefined) && JSON.stringify(more);
  return [group.title, group.note, title, said].filter(Boolean).join("\u0001");
}

/** Gives each list that can be ticked its place: the headings over it and its title, with its lines where others have those too. */
export function placed(root: Root): Root {
  const whole = JSON.stringify(root);
  const lists: { props: { kept?: Kept }; at: string; alike: string; before: string }[] = [];
  const walk = (nodes: Node[], over: string[]) => {
    let heading = "";
    for (const node of nodes) {
      if (node.type === "Section") heading = [node.props.title, node.props.text].filter(Boolean).join("\u0001");
      const under = [...over, heading].filter(Boolean);
      if (node.type === "List") {
        const groups: { title: string; note?: string | undefined; rows: Row[] }[] = "groups" in node.props ? node.props.groups : [{ title: "", rows: node.props.rows }];
        const lines = groups.flatMap((g) => g.rows.filter((r) => r.tick).map((r) => ({ words: r.title, all: lineText(r, g) })));
        const title = node.props.title ?? "";
        if (lines.length) lists.push({ props: node.props as { kept?: Kept }, at: JSON.stringify([under, title]), alike: JSON.stringify([title, lines.map((l) => l.all)]), before: JSON.stringify([title, lines.map((l) => l.words)]) });
      }
      walk(node.children ?? [], under);
    }
  };
  walk(root.children, []);
  // Order must not say which list is which, or one put before another takes its ticks. Lists with the same
  // lines too cannot be told apart, so theirs last only while the whole document is as it was.
  const at = lineKeys(lists.map((l) => {
    const here = lists.filter((o) => o.at === l.at);
    return here.length === 1 ? l.at : l.at + l.alike + (here.filter((o) => o.alike === l.alike).length > 1 ? whole : "");
  }));
  lists.forEach((l, i) => { l.props.kept = { at: at[i]!, alone: lists.filter((o) => o.before === l.before).length === 1 }; });
  return root;
}

/** What each line is kept as. The same words a second time are another line. */
export function lineKeys(texts: string[]): string[] {
  const seen = new Map<string, number>();
  return texts.map((text) => {
    const nth = seen.get(text) ?? 0;
    seen.set(text, nth + 1);
    return `${hashText(text)}.${nth}`;
  });
}

/** Where one list's ticks are kept, under the document or the message it came in. */
export const tickKey = (of: string, at: string) => `nora:ticks:${of}:${at}`;

export function readLines(store: Store | null | undefined, key: string | null): Set<string> {
  try {
    const kept: unknown = JSON.parse((key && store?.getItem(key)) || "[]");
    return new Set(Array.isArray(kept) ? kept.filter((k) => typeof k === "string") : []);
  } catch {
    return new Set();
  }
}

/** False when the device refused to keep them. */
export function writeLines(store: Store | null | undefined, key: string | null, ticked: Set<string>): boolean {
  try {
    if (!store || !key) return false;
    if (ticked.size) store.setItem(key, JSON.stringify([...ticked]));
    else store.removeItem(key);
    return true;
  } catch {
    return false;
  }
}

/** Ticks were once kept by position, under a list's title and lines. The list that is alone with
 * those takes them over, once. Where two have them nobody can say whose they were, so neither does. */
export function takeOver(store: Store | null | undefined, before: string, key: string, lines: (string | null)[], alone: boolean) {
  const old = readTicks(store, before, lines.length);
  if (!old.length) return;
  try {
    if (alone && !writeLines(store, key, new Set([...readLines(store, key), ...old.flatMap((i) => lines[i] ?? [])]))) return;
    store!.removeItem(before);
  } catch { /* they are taken over another time */ }
}
