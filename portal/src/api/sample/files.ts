// The files that the sample's Nora made and sent: one of each kind the page tells apart.
import { attempt } from "../../shell/store";
import type { Schemas } from "../client";
import { ago, nothing, ok, page, people, roomRef, rooms, UNIT } from "./common";
import { samplePicture } from "./pictures";

const as = (type: string, bytes: string) => `data:${type};base64,${btoa(bytes)}`;
const word = (n: number, wide: number) => Array.from({ length: wide }, (_, i) => String.fromCharCode((n >> (8 * i)) & 255)).join("");
/** Two soft notes, one after the other, as a sound file holds them. */
function sound(): string {
  const rate = 8_000, notes = Array.from({ length: rate * 2 }, (_, i) => String.fromCharCode(128 + Math.round(30 * Math.sin((2 * Math.PI * i * (i < rate ? 330 : 440)) / rate) * (1 - (i % rate) / rate)))).join("");
  return `RIFF${word(36 + notes.length, 4)}WAVEfmt ${word(16, 4)}${word(1, 2)}${word(1, 2)}${word(rate, 4)}${word(rate, 4)}${word(1, 2)}${word(8, 2)}data${word(notes.length, 4)}${notes}`;
}

const HELD: Record<string, () => string> = {
  "file-trail": () => as("application/pdf", "%PDF-1.4\n%%EOF"),
  "file-tune": () => as("audio/wav", sound()),
  "file-view": () => samplePicture("ridge")!,
  "file-kyoto": () => as("text/csv", "day,plan\n1,Walk the river\n2,Higashiyama before eight\n"),
  "file-photos": () => as("application/zip", "PK"),
};
const opened = new Map<string, string>();
/** The bytes of a sample file, by the key its read gave, under an address that a tab of its own takes as it takes Nora's. */
export function sampleFile(key: string): string | null {
  if (sent.has(key)) return opened.get(key)!;
  const text = HELD[key]?.() ?? bytesSent(key);
  if (!text || !URL.createObjectURL) return text ?? null;
  const [, type, coded, data] = /^data:([^;,]+)(;base64)?,(.*)$/s.exec(text)!;
  const bytes = coded ? Uint8Array.from(atob(data!), (c) => c.charCodeAt(0)) : decodeURIComponent(data!);
  if (!opened.has(key)) opened.set(key, attempt(() => URL.createObjectURL(new Blob([bytes], { type: type! })), text));
  return opened.get(key)!;
}

/** The types this Nora knows by how a file begins; any other is a file of no type. */
const BEGINS: [string, RegExp][] = [["image/png", /^\x89PNG/], ["image/jpeg", /^\xff\xd8\xff/], ["image/gif", /^GIF8/], ["image/webp", /^RIFF.{4}WEBP/s], ["audio/wav", /^RIFF.{4}WAVE/s], ["application/pdf", /^%PDF/], ["audio/webm", /^\x1a\x45\xdf\xa3/], ["audio/ogg", /^OggS/], ["audio/mp4", /^.{4}ftyp(M4A|iso5|isom)/s], ["video/mp4", /^.{4}ftyp/s], ["video/quicktime", /^.{4}ftypqt/s], ["application/zip", /^PK/]];
/** What was sent in from this page, until the page is left; each goes with one message. */
const sent = new Map<string, Schemas["BlobRef"]>(), spent = new Set<string>();
export function takeFile(key: string, bytes: ArrayBuffer): Schemas["file_uploads.envelope"] {
  const head = String.fromCharCode(...new Uint8Array(bytes.slice(0, 16))), media_type = BEGINS.find(([, begins]) => begins.test(head))?.[0] ?? "application/octet-stream";
  if (!sent.has(key)) {
    sent.set(key, { key, hash: key.replaceAll("-", "").padEnd(64, "0"), media_type, size: bytes.byteLength, width: null, height: null });
    opened.set(key, attempt(() => URL.createObjectURL(new Blob([bytes], { type: media_type })), ""));
  }
  return ok(sent.get(key)!);
}
const INLINE = /^(image|audio|video)\//;
const kindOf = (type: string, voice: boolean): Schemas["MessageAttachment"]["kind"] => (!INLINE.test(type) ? "file" : voice && type.startsWith("audio/") ? "voice" : type.split("/")[0] as "image" | "audio" | "video");
/** The files a message names, as its line gives them back; null when one of them is not theirs to send, or went already. */
export function goWith(named: { key: string; name?: string | null; voice?: boolean }[], sent_at: string): Schemas["MessageAttachment"][] | null {
  if (named.some(({ key }) => !sent.has(key) || spent.has(key))) return null;
  return named.map(({ key, name = null, voice = false }) => { spent.add(key); const blob = sent.get(key)!; return { id: `sent-${key}`, kind: kindOf(blob.media_type, voice), name, sent_at, blob }; });
}

const items = (): Schemas["ExportItem"][] => [
  { id: "file-trail", title: "peak-trail.pdf", kind: "link", media_type: "application/pdf", size: 182_000, platform: "signal", room: roomRef(rooms.hikers), created_at: ago(20), revised: true },
  { id: "file-view", title: "the-view-from-the-ridge.png", kind: "chat", media_type: "image/png", size: 1_240_000, platform: "signal", room: roomRef(rooms.hikers), created_at: ago(26), revised: false },
  { id: "file-tune", title: "two-notes.wav", kind: "chat", media_type: "audio/wav", size: 16_044, platform: "signal", room: roomRef(rooms.hikers), created_at: ago(30), revised: false },
  { id: "file-kyoto", title: "kyoto-days.csv", kind: "chat", media_type: "text/csv", size: 4_100, platform: "portal", room: null, created_at: ago(24 * 2), revised: false },
  { id: "file-photos", title: "every-photograph-of-the-flat-before-the-painters-came-and-after-they-left.zip", kind: "link", media_type: "application/zip", size: 21_600_000, platform: "whatsapp", room: roomRef(rooms.flat), created_at: ago(24 * 16), revised: false },
];
export const files = (room: string | null = null): Schemas["computer_exports.list"] => ok(page(items().filter((f) => !room || f.room?.id === room), "created_at desc,id"));
export function fileItem(id: string): Schemas["computer_exports.item"] | null {
  const item = items().find((f) => f.id === id);
  return item ? ok({ ...item, blob: { key: id, hash: "0".repeat(64) } }) : null;
}

type Sent = { room: keyof typeof rooms; hours: number; name: string | null; type: string; size: number; by: { id: string; name: string } | null };
const { you, theo, mei, ravi } = people;
/** What people sent in the rooms as files, newest first. Null is one that was taken back, which leaves a page shorter. */
const SENT: (Sent | null)[] = [
  { room: "hikers", hours: 5, name: "ridge-walk-kit-list.pdf", type: "application/pdf", size: 96_000, by: mei },
  { room: "flat", hours: 9, name: "lease-2027-draft.docx", type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", size: 48_200, by: theo },
  { room: "hikers", hours: 22, name: "birdsong-at-the-reservoir.wav", type: "audio/wav", size: 16_044, by: ravi },
  null,
  { room: "hikers", hours: 28, name: "دليل المسار إلى القمة.pdf", type: "application/pdf", size: 310_000, by: theo },
  { room: "hikers", hours: 50, name: `${"every_bus_and_ferry_back_from_the_trailhead_after_dark_".repeat(3)}.xlsx`, type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", size: 73_500, by: you },
  { room: "hikers", hours: 74, name: "<img src=x onerror=alert(1)>.html", type: "text/html", size: 1_200, by: ravi },
  { room: "flat", hours: 98, name: "boiler-manual.pdf", type: "application/pdf", size: 4_800_000, by: you },
  { room: "hikers", hours: 120, name: null, type: "", size: 2_048, by: null },
  // A whole stretch of which nothing is left.
  ...Array<null>(13).fill(null),
  ...Array.from({ length: 18 }, (_, i): Sent => ({ room: "hikers", hours: 24 * 7 * (i + 1), name: `sunday-walk-${18 - i}.gpx`, type: "application/gpx+xml", size: 41_000 + 900 * i, by: [mei, ravi, theo][i % 3]! })),
];
const attachments = (): (Schemas["AttachmentItem"] | null)[] => SENT.map((s, i) => s && {
  id: `came-${i}`, name: s.name, sent_at: ago(s.hours), sent_by: s.by, source: { kind: "room", room: roomRef(rooms[s.room]) },
  blob: { key: `came-${i}`, hash: i.toString(16).padStart(64, "0"), media_type: s.type, size: s.size },
});
/** Its bytes, as a shared room's leave: of no type, unless they prove one that nothing runs. */
function bytesSent(key: string): string | undefined {
  const file = attachments().find((f) => f?.blob.key === key);
  return file ? (file.blob.media_type === "audio/wav" ? as("audio/wav", sound()) : as("application/octet-stream", "sample")) : undefined;
}

/** How many rows this Nora looks through for a page, however many are asked for. */
const ROWS = 10;
/** A page of them, which may be short or empty and still not be the last; null where the place to go on from is gone. */
export function attachmentList({ unit, room, cursor, limit }: { unit: string; room: string | null; cursor: string | null; limit: number }): Schemas["attachments.list"] | null {
  if (unit !== UNIT || (room && !Object.values(rooms).some((r) => r.id === room))) return nothing();
  const from = cursor === null ? 0 : Number(cursor), all = attachments().filter((f) => !f || !room || (f.source.kind === "room" && f.source.room.id === room));
  if (!Number.isInteger(from) || from < 0 || from > all.length) return null;
  const to = from + Math.min(limit, ROWS);
  return ok({ ...page(all.slice(from, to).filter((f) => f !== null), "sent_at desc,id"), next_cursor: to < all.length ? String(to) : null });
}
export const attachmentItem = (id: string): Schemas["attachments.item"] => { const found = attachments().find((f) => f?.id === id); return found ? ok(found) : nothing(); };
