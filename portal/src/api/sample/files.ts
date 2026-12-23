// The files that the sample's Nora made and sent: one of each kind the page tells apart.
import { attempt } from "../../shell/store";
import type { Schemas } from "../client";
import { ago, ok, page, roomRef, rooms } from "./common";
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
  const text = HELD[key]?.();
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
export const files = (): Schemas["computer_exports.list"] => ok(page(items(), "created_at desc,id"));
export function fileItem(id: string): Schemas["computer_exports.item"] | null {
  const item = items().find((f) => f.id === id);
  return item ? ok({ ...item, blob: { key: id, hash: "0".repeat(64) } }) : null;
}
