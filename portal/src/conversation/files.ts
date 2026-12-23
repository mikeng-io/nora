// The files beside the words being typed. Each goes to Nora as soon as it is chosen, so that one
// she cannot take is known before the message goes. Its bytes stay in this page's memory.
import { useQuery } from "@tanstack/react-query";
import { live } from "../api/changes";
import { SignedOut, type Schemas } from "../api/client";
import { upload } from "../api/uploads";
import { askAgain, certain, session } from "../shell/session";
import { store } from "../shell/store";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useNow } from "../now";
import { choose, markFile, takeOff, unsent, type Chosen } from "./unsent";

export type Limits = Schemas["Uploads"];
type Bytes = { file: Blob; left: AbortController; /** A small picture of it, and where the page can play it. */ thumb?: string; sound?: string };

const bytes = new Map<string, Bytes>();
/** The keys of those whose last try got no answer, and another number whenever a small picture is ready. */
export const trying = store<ReadonlySet<string>>(new Set());
export const pictured = store(0);
/** The names of files that were not taken because a message holds no more. */
export const leftOut = store<string[]>([]);

/** Nora lets go of what no message took within a day. */
const KEPT = 23 * 60 * 60_000;
/** How it stands with a chosen file: `elsewhere` is not in yet, and its bytes are not in this page; `old` she has let go of. */
export function standing(file: Chosen): "held" | "coming" | "trying" | "elsewhere" | "old" | NonNullable<Chosen["fault"]> {
  if (file.fault) return file.fault;
  if (file.held) return Date.now() - file.held > KEPT ? "old" : "held";
  return !bytes.has(file.key) ? "elsewhere" : trying.get().has(file.key) ? "trying" : "coming";
}
/** What this Nora takes with a message; null while she takes no files or has not said. */
export const useLimits = (): Limits | null => useQuery(q.installation).data?.payload?.items[0]?.uploads ?? null;
/** Whether Nora has every file there is beside the words, and a message holds that many, so that they can go. */
export function useAllHeld(): boolean {
  const { files } = unsent.use(), limits = useLimits();
  useNow();
  return files.length <= (limits?.count ?? Infinity) && files.every((f) => standing(f) === "held");
}

/** The recording under way, by its number: its note is one of the files already. */
let seat = 0;
export const keepSeat = (recording: number) => { seat = recording; };
export const giveSeat = (recording: number) => { if (seat === recording) seat = 0; };

export const thumbOf = (key: string) => bytes.get(key)?.thumb;
/** The same bytes as a sound, whatever they were called: an address of them can be played, and never opened as a page. */
const asSound = (file: Blob) => new Blob([file], { type: /^audio\/[\w.+-]+$/.test(file.type) ? file.type : "audio/webm" });
export function soundOf(key: string): string | undefined {
  const has = bytes.get(key);
  return has && (has.sound ??= URL.createObjectURL(asSound(has.file)));
}

/** What is neither beside the words nor in a message that waits is let go of, with whatever of it is under way. */
let { who: owner } = unsent.get();
unsent.subscribe(() => {
  // The names of files are their owner's too.
  if (unsent.get().who !== owner) { ({ who: owner } = unsent.get()); leftOut.set([]); }
  if (!bytes.size) return;
  const { files, waiting } = unsent.get(), used = new Set([...files, ...waiting.flatMap((w) => w.files ?? [])].map((f) => f.key));
  for (const [key, { left, thumb, sound }] of bytes) {
    if (used.has(key)) continue;
    bytes.delete(key);
    left.abort();
    for (const url of [thumb, sound]) if (url) URL.revokeObjectURL(url);
  }
});

/** Another number whenever the way to Nora may be open again, or somebody does not want to wait. Those that wait try at once then. */
const anew = store(0);
export const tryNow = () => anew.set(anew.get() + 1);
// It is sure again who is here once the connection or the page is back, and notices come again once Nora is.
let sure = session.get().sure;
session.subscribe(() => { const was = sure; ({ sure } = session.get()); if (sure && !was) tryNow(); });
live.subscribe(() => { if (live.get()) tryNow(); });

const pause = (ms: number, left: AbortSignal) => new Promise<void>((go) => {
  const end = () => { clearTimeout(timer); off(); left.removeEventListener("abort", end); go(); };
  const timer = setTimeout(end, ms), off = anew.subscribe(end);
  left.addEventListener("abort", end);
});
const setTrying = (key: string, on: boolean) => { const all = new Set(trying.get()); if (on) all.add(key); else all.delete(key); trying.set(all); };

/** One after the other: each is held whole in memory while it is read and sent. */
let line: Promise<unknown> = Promise.resolve();
const inTurn = <T>(work: () => Promise<T>): Promise<T> => { const mine = line.then(work); line = mine.catch(() => {}); return mine; };

const SOON = 5_000, SELDOM = 2 * 60_000;
/** Sends one file until Nora has it or says that she will not. */
async function bring(key: string) {
  const { file, left } = bytes.get(key)!;
  let wait = SOON;
  while (!left.signal.aborted) {
    let seen = anew.get();
    const done = await inTurn(async () => {
      if (left.signal.aborted) return null;
      const { who } = unsent.get();
      if (who === null || !navigator.onLine || !(await certain()) || who !== unsent.get().who) return null;
      const whole = await file.arrayBuffer().catch(() => null);
      // What happens from here on may be news that this try came too early for.
      seen = anew.get();
      return whole ? upload(who, key, whole, left.signal) : { outcome: "unread" } as const;
    }).catch((e) => { if (e instanceof SignedOut && !left.signal.aborted) askAgain(); return { outcome: "unavailable" } as const; });
    if (left.signal.aborted) break;
    if (done && done.outcome !== "unavailable") {
      markFile(key, done.outcome === "held" ? { held: Date.now(), type: done.type } : { fault: done.outcome });
      break;
    }
    setTrying(key, true);
    // Each try sends the whole file, so a Nora who is away is asked less and less often, until something changed. That may be while her last answer was still on its way.
    if (seen === anew.get()) await pause(done ? wait : SOON, left.signal);
    if (seen !== anew.get()) wait = SOON;
    else if (done) wait = Math.min(wait * 2, SELDOM);
  }
  setTrying(key, false);
}

/** A picture as small as it is shown, made off the page's own thread, for a row of photos as they were taken would hold it up. */
async function shrink(key: string, file: Blob) {
  try {
    const whole = await createImageBitmap(file), scale = Math.min(1, 176 / Math.min(whole.width, whole.height));
    const small = Object.assign(document.createElement("canvas"), { width: Math.max(1, Math.round(whole.width * scale)), height: Math.max(1, Math.round(whole.height * scale)) });
    small.getContext("2d")!.drawImage(whole, 0, 0, small.width, small.height);
    whole.close();
    const made = await new Promise<Blob | null>((go) => small.toBlob(go, "image/webp", 0.85)), has = bytes.get(key);
    if (made && has) { has.thumb = URL.createObjectURL(made); pictured.set(pictured.get() + 1); }
  } catch { /* A picture that this browser cannot draw is shown by its name. */ }
}

/** What Nora takes in no name: control characters, halves of a character, and marks that turn the direction of the text around them. */
const UNSEEN = /[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\p{Cs}]/gu;
/** A name as Nora takes it: without what nobody sees, no longer than she allows and with its ending kept. */
export function named(raw: string): string {
  const name = raw.replace(UNSEEN, "").trim() || t("file.other");
  const all = [...name], end = [...(/\.[^.]{1,12}$/.exec(name)?.[0] ?? "")];
  return all.length <= 255 ? name : all.slice(0, 255 - end.length).concat(end).join("");
}

/** Takes files in the order they were chosen, as many as a message holds. A voice note is there nowhere else, so it is always taken. */
export function bringFiles(files: readonly File[], limits: Limits, voice = false) {
  if (unsent.get().who === null) return;
  const room = voice ? files.length : Math.max(0, limits.count - unsent.get().files.length - (seat ? 1 : 0));
  leftOut.set(files.slice(room).map((f) => named(f.name)));
  for (const file of files.slice(0, room)) {
    const key = crypto.randomUUID(), type = file.type.split(";")[0]!;
    const fault = file.size > limits.size ? "large" as const : file.size === 0 ? "empty" as const : limits.media_types && !limits.media_types.includes(type) ? "refused" as const : undefined;
    bytes.set(key, { file, left: new AbortController() });
    choose([{ key, name: voice ? null : named(file.name), type, size: file.size, voice }]);
    if (fault) { markFile(key, { fault }); continue; }
    if (type.startsWith("image/")) void shrink(key, file);
    void bring(key);
  }
}

/** Sends one that was spoilt on its way once more. */
export function bringAgain(key: string) {
  if (!bytes.has(key)) return;
  markFile(key, { fault: undefined });
  void bring(key);
}

/** The files of a message that Nora did not take, beside the words again: those whose bytes are still here go to her anew, under new keys. The others are named. */
export function takeBack(files: NonNullable<ReturnType<typeof unsent.get>["waiting"][number]["files"]>, limits: Limits | null | undefined) {
  const here = limits ? files.filter((f) => bytes.has(f.key)) : [];
  const held = here.map((f) => ({ voice: f.voice, file: new File([bytes.get(f.key)!.file], f.name ?? "", { type: f.type }) }));
  const lost = files.filter((f) => !here.includes(f)).map((f) => f.name ?? "");
  for (const { voice, file } of held) { bringFiles([file], limits!, voice); lost.push(...leftOut.get()); }
  leftOut.set(lost);
}

/** The files beside the words, which go with the message that is sent now. */
export function withWords() {
  return unsent.get().files.map(({ key, name, type, size, voice }) => ({ key, name, type, size, voice }));
}
export const sentAlong = () => takeOff(...unsent.get().files.map((f) => f.key));
