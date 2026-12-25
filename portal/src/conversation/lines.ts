import { t, type MessageKey } from "../i18n";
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

/** An id that only the site can read: letters and digits mixed in one long word, or capitals strewn over it. */
const coded = (word: string) => /^\S{6,}$/.test(word) && ((/\d/.test(word) && /\p{L}/u.test(word)) || /\p{Ll}\p{Lu}.*\p{Ll}\p{Lu}/u.test(word));
/** The site an address leads to, and the last of its path that reads as words. */
export function placeOf(address: string): { site: string; page: string | null } {
  const { hostname, pathname } = new URL(address);
  const read = (part: string) => { try { return decodeURIComponent(part); } catch { return ""; } };
  const pages = pathname.split("/").map((part) => read(part).replace(/\.\w{2,5}$/, "").replace(/[-_+\s]+/g, " ").trim());
  return { site: hostname.replace(/^www\./, ""), page: pages.findLast((page) => /\p{L}{3}/u.test(page) && !coded(page)) ?? null };
}
/** A post somebody passed on, as a room writes it down: "[shared reel by @cook https://… — Noodles at home]". A bot's card without words is "[embed]". */
const SHARED = /\[shared (\w+)(?: by @([\w.]+))?(?: (https?:\/\/[^\s\]]+))?(?: — ([^\]]*))?\]|\[embed\]/g;
const SHARES: Record<string, [alone: MessageKey, by: MessageKey]> = { post: ["shared.post", "shared.postBy"], reel: ["shared.reel", "shared.reelBy"], story: ["shared.story", "shared.storyBy"] };
/** Words, web addresses and what was passed on, one after another. `leads` is where a name that is no address itself leads. */
export type Piece = { text: string; address?: true; leads?: string | null; caption?: string };
export function piecesOf(text: string): Piece[] {
  const all: Piece[] = [];
  let from = 0;
  for (const { 0: found, 1: kind, 2: by, 3: address, 4: caption, index } of text.matchAll(SHARED)) {
    all.push(...addresses(text.slice(from, index)));
    const [alone, whose] = SHARES[kind ?? ""] ?? SHARES.post!;
    all.push({ text: !kind ? t("shared.card") : by ? t(whose, { by }) : t(alone), leads: address && URL.canParse(address) ? address : null, ...(caption && { caption }) });
    from = index + found.length;
  }
  return [...all, ...addresses(text.slice(from))];
}
/** Whether all of it was passed on, and none of it is in somebody's own words. */
export const onlyShared = (text: string): boolean => piecesOf(text).every((p) => p.leads !== undefined || !p.text.trim());
/** Words where they stand too small for a link: each web address by its site and page, what was passed on by what it says and else by whose it is, and none of the marks that only make a word heavy. */
export const shortly = (text: string): string =>
  piecesOf(text).map((p) => {
    if (p.leads !== undefined) return p.caption ?? p.text;
    if (!p.address) return p.text.replace(/(?<![\p{Script=Latin}\p{N}])(\*\*|``?`?)(?=\S)([^\n]*?\S)\1(?![0-9])/gu, "$2");
    const { site, page } = placeOf(p.text);
    return page ? `${site} · ${page}` : site;
  }).join("").trim();
/** Whether nothing was said but a web address. */
export const onlyLink = (text: string): boolean => addresses(text).every((part) => part.address || !part.text.trim());
