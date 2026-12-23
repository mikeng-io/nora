import { LONGEST, type Answered, type Answering, type PortalLine } from "../api/messages";

/** Which of the waiting lines can go: a read shows it, or it was sent and the reads have long moved past it. */
export function shown(sent: { id: string; line?: string; sent?: number }[], lines: PortalLine[], readAt: number): string[] {
  const ids = new Set(lines.map((l) => l.id));
  return sent.filter((w) => ids.has(w.line ?? w.id) || (w.sent !== undefined && readAt > w.sent + 10_000)).map((w) => w.id);
}

/** Where the picked words stand in her line, which the page shows with its runs of spaces drawn together. All of it, words from beside it and more than Nora takes are no part of it: then the line as a whole is meant. */
export function partOf(line: string, picked: string): Answering["part"] {
  const found = new RegExp(picked.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+")).exec(line);
  if (!found || found[0] === line.trim() || [...found[0]].length > LONGEST) return null;
  return [found.index, found.index + found[0].length];
}

/** What a message answers, as this device may keep it: which line, and where the picked words stand in it. */
export const answering = ({ line, part }: Answered, lines: PortalLine[]): Answering =>
  ({ line, part: part === null ? null : partOf(lines.find((l) => l.id === line)?.text ?? "", part) });

/** The words of hers that a message answers, as far as they can be read here. */
export function answered({ line, part }: Answered | Answering, lines: PortalLine[]): string {
  if (typeof part === "string") return part;
  const text = lines.find((l) => l.id === line)?.text ?? "";
  return part ? text.slice(...part) : text;
}

/** An address ends where a sentence goes on: at a space, or at the marks that Chinese writes without one. */
const ADDRESS = /\bhttps?:\/\/[^\s<>"「」『』《》【】（）、。，；：！？“”‘’]+/gi;
/** Without what closes the sentence or the bracket around it. */
function bare(address: string): string {
  const cut = address.replace(/[.,;:!?'*`]+$/, "");
  const open = { ")": "(", "]": "[" }[cut.at(-1)!];
  return open && cut.split(open).length < cut.split(cut.at(-1)!).length ? bare(cut.slice(0, -1)) : cut;
}

/** Words with the web addresses in them told apart. One whose site is not plainly readable stays words, for it could pass for another. */
export function addresses(text: string): { text: string; address?: true }[] {
  const all: { text: string; address?: true }[] = [];
  let from = 0;
  for (const { 0: found, index } of text.matchAll(ADDRESS)) {
    const address = bare(found);
    if (!/^https?:\/\/[a-z0-9.-]+(:\d+)?([/?#]|$)/i.test(address) || !URL.canParse(address)) continue;
    if (index > from) all.push({ text: text.slice(from, index) });
    all.push({ text: address, address: true });
    from = index + address.length;
  }
  if (from < text.length) all.push({ text: text.slice(from) });
  return all;
}
