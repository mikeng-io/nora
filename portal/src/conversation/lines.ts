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
