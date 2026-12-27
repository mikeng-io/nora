// This device as the one that plays. The sound is a plain audio element that belongs to no page,
// so it goes on while the person looks at something else or locks the screen.
import { SignedOut } from "../api/client";
import { askAgain, session } from "../shell/session";
import { onlyHere } from "../shell/onlyHere";
import { attempt, store } from "../shell/store";
import { change, loudnessOf, pictureOf, soundOf, type Ask, type Do, type Entry, type Music } from "./data";

/** The unit whose music this device plays. */
export const here = store<string | null>(null);
/** This page of this device, for as long as it is open. */
export const device = crypto.randomUUID();
const PLAYED = "nora/played-here";
/** The page that last played in this tab, if this one is it loaded again. A copied tab takes the note with it, and is not. */
export const before = attempt(() => ((performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming).type === "reload" ? sessionStorage.getItem(PLAYED) : null), null);
/** What sounds on this device, or is held in a pause here. It is ahead of Nora's list until she has answered. */
export const local = store<{ entry: Entry; paused: boolean } | null>(null);
onlyHere(() => local.get()?.paused === false || owed.length > 0);
/** What was done here and Nora refused, with how her list then stood: it is said only while that still stands. */
export const refused = store<{ unit: string; entry: string | undefined; paused: boolean | undefined } | null>(null);
/** A song this device went past and Nora has not answered for: `unanswered` once she was asked in vain. */
export const passing = store<"told" | "unanswered" | null>(null);
/** Two presses of Skip this close together are one. */
const ONCE = 500;
let skipped = 0;

const EVERY = 2_000;
/** For how many seconds of a song that comes slowly the next one waits. */
const PATIENT = 10;
/** A number as a WAV header writes it, lowest byte first. */
const bytes = (value: number, long: number) => String.fromCharCode(...Array.from({ length: long }, (_, i) => (value >> (8 * i)) & 255));
/**
 * A second of silence: an iPhone lets a page start a sound later only on an element a touch has started once.
 * Not shorter: Chrome pauses a song that begins in the moment an empty clip ends, and the group's music with it.
 */
const NOTHING = `data:audio/wav;base64,${btoa(`RIFF${bytes(8036, 4)}WAVEfmt ${bytes(16, 4)}${bytes(1, 2)}${bytes(1, 2)}${bytes(8000, 4)}${bytes(8000, 4)}${bytes(1, 2)}${bytes(8, 2)}data${bytes(8000, 4)}${"\x80".repeat(8000)}`)}`;

let audio: HTMLAudioElement | null = null;
/** A second element that holds the next song ready. An iPhone takes seconds to open even a song it already has. */
let spare: HTMLAudioElement | null = null;
let playing: Entry | null = null;
let after: Entry | null = null;
/** What this device did by itself and Nora has not answered yet, in order. Until she has, her list is behind this device. */
let owed: Do[] = [];
let telling = false;
/** The next song, whole on this device before its turn, so that it follows without a silence. `again` is when it may be asked for once more. */
type Whole = { song: string; url: string | null; again: number; stop: AbortController };
let ahead: Whole | null = null;
/** Between which seconds a song is heard. The silence at its two ends is not played. */
const heard = new Map<string, { from: number; to: number }>();
/** The whole song that sounds now, if it was held before its turn. */
let sounding: Whole | null = null;
/** What this device began by playing here, named in what it says of itself, and how often it has said where it is. */
let begun = "", number = 0;
let revision = 0, start = 0, spoke = 0, timer: ReturnType<typeof setInterval> | undefined, whose: string | null = null;
/** Whether the list has the song paused, so that only what a person does on this device is told. */
let still = false;
let told: (m: Music) => void = () => {};

function show() {
  const was = local.get();
  if (!playing) local.set(null);
  else if (was?.entry !== playing || was.paused !== still) local.set({ entry: playing, paused: still });
}

/** Where what Nora answers goes, besides here. */
export function onTold(l: (m: Music) => void) {
  told = l;
}

/** Where the song is on this device. */
export const position = () => (audio && playing ? audio.currentTime : 0);

/** Asks for a change, and does here what the answer says. */
export async function tell(unit: string, d: Do | Ask) {
  const answer = await change(unit, d);
  // Something was done since, so what was refused before is no longer what to say.
  if (answer.outcome === "complete" && d.kind !== "report") refused.set(null);
  if (answer.list) { told(answer.list); follow(answer.list); }
  // The group's music is no longer theirs.
  else if (answer.outcome !== "unavailable" && here.get() === unit) quiet();
  return answer;
}
/** Nobody is there to be told that an answer never came. That they are signed out has to be asked. */
const lost = (e: unknown) => { if (e instanceof SignedOut) askAgain(); return null; };

function owes(vain = false) {
  passing.set(!owed.some((d) => d.kind === "go_past") ? null : vain || passing.get() === "unanswered" ? "unanswered" : "told");
}

/** Tells what this device did by itself, again and again until Nora has answered. */
async function owe(d?: Do) {
  if (d) owed.push(d);
  owes();
  if (telling) return;
  telling = true;
  for (let first = owed[0], unit = here.get(); first && unit; first = owed[0], unit = here.get()) {
    const answer = await change(unit, first).catch(lost);
    if (!answer || answer.outcome === "unavailable") { owes(true); break; }
    if (owed[0] !== first) break;
    // Without a list the group's music is no longer theirs, and there is nothing to say it of.
    if (!answer.list) { quiet(); break; }
    // Her list says how things stand, and following it takes the sound back there.
    if (answer.outcome !== "complete") refused.set({ unit, entry: answer.list.now?.song.id, paused: answer.list.now?.paused });
    owed.shift();
    owes();
    told(answer.list);
    follow(answer.list);
  }
  telling = false;
}

/** Says where it is, and hears in the answer what the others did. It is said from the sound's own clock, which a locked phone keeps running. */
function speak() {
  const unit = here.get();
  if (!unit || Date.now() - spoke < EVERY - 100) return;
  spoke = Date.now();
  if (owed.length) void owe();
  else void tell(unit, { id: crypto.randomUUID(), kind: "report", subject: begun, number: ++number, entry: playing?.id ?? null, played_seconds: position() }).catch(lost);
}

function make(): HTMLAudioElement {
  const a = new Audio();
  a.preload = "auto";
  // The two change places, so each listens only while it is the one that sounds.
  const on = (what: string, then: () => void) => a.addEventListener(what, () => { if (a === audio) then(); });
  on("timeupdate", () => { if (playing && a.currentTime >= (heard.get(playing.song)?.to ?? Infinity)) onward(); else speak(); });
  a.addEventListener("loadedmetadata", () => {
    const from = a === audio ? start : heard.get(ahead?.song ?? "")?.from ?? 0;
    if (from > 0) a.currentTime = from;
  });
  on("ended", onward);
  // Paused or resumed from the lock screen, a headset or a phone call: the others are told.
  on("pause", () => { if (here.get() && playing && a.paused && !a.ended && !still) tellPaused(true); });
  on("play", () => { if (here.get() && playing && !a.paused && still) tellPaused(false); });
  on("error", () => void failed());
  // Should a phone start the other one by itself, two songs sound at once. It is stopped, and whoever runs Nora is told.
  a.addEventListener("play", () => {
    if (a === audio || a.paused || a.src === NOTHING) return;
    a.pause();
    reportError(new Error("A song started before its turn"));
  });
  return a;
}

function tellPaused(paused: boolean) {
  still = paused;
  show();
  void owe({ id: crypto.randomUUID(), kind: paused ? "pause" : "resume", playing: begun });
}

/** A press on this device: the sound follows it at once. Also where no sound comes, so that no event of it would tell. */
export function press(paused: boolean) {
  if (!here.get() || !playing) return;
  refused.set(null);
  tellPaused(paused);
  if (paused) audio!.pause();
  else sound();
}
/** A press of Skip this soon after another is the same press, on the device that plays or on any other. */
export function twice(): boolean {
  if (Date.now() - skipped < ONCE) return true;
  skipped = Date.now();
  return false;
}

/** One press too many passes over somebody's song: none counts while the last waits for Nora, nor as a double press. */
export function skip(): boolean {
  if (passing.get() || twice()) return false;
  refused.set(null);
  onward();
  return true;
}

async function listen(song: string) {
  if (heard.has(song)) return;
  const loud = await loudnessOf(song).then((r) => r.payload, () => null);
  if (loud) heard.set(song, { from: loud.from, to: loud.to });
}

/** Fetches the next song. One that cannot be fetched is asked for again after a while, and when its turn comes. */
async function fetchAhead(song: string) {
  if (ahead?.song === song && Date.now() < ahead.again) return;
  drop(ahead);
  ahead = null;
  // Small, and needed at once if its turn comes early.
  const known = listen(song);
  // On a slow line it would hold up the song that sounds now. Every report's answer brings it here again.
  if (!sounding && audio!.readyState < 4 && position() - start < PATIENT) return;
  const mine: Whole = (ahead = { song, url: null, again: Infinity, stop: new AbortController() });
  const [whole] = await Promise.all([fetch(soundOf(song), { signal: mine.stop.signal }).then((r) => (r.ok ? r.blob() : null)).catch(() => null), known]);
  if (ahead !== mine) return;
  if (!whole) { mine.again = Date.now() + 5_000; return; }
  mine.url = URL.createObjectURL(whole);
  hold();
}
function hold() {
  if (!ahead?.url) return;
  spare!.src = ahead.url;
  spare!.load();
}
function drop(one: Whole | null) {
  one?.stop.abort();
  if (one?.url) URL.revokeObjectURL(one.url);
}

function load(entry: Entry, at: number) {
  const { song, title, artist } = entry;
  playing = entry;
  after = null;
  const from = heard.get(song)?.from ?? 0;
  start = at > 1 ? Math.max(at, from) : from;
  void listen(song);
  still = false;
  const was = sounding;
  sounding = ahead?.song === song && ahead.url ? ahead : null;
  if (sounding) {
    ahead = null;
    [audio, spare] = [spare, audio];
    spare!.pause();
    if (Math.abs(audio!.currentTime - start) > 0.05) audio!.currentTime = start;
  } else {
    // Its turn came before it was whole: it is asked for from its start, and only once at a time.
    if (ahead?.song === song) { drop(ahead); ahead = null; }
    audio!.src = soundOf(song);
  }
  drop(was);
  sound(!!sounding);
  show();
  if (!navigator.mediaSession) return;
  const picture = pictureOf(entry.picture);
  navigator.mediaSession.metadata = new MediaMetadata({ title, artist: artist ?? "", artwork: picture ? [{ src: new URL(picture, location.href).href }] : [] });
}

/** `changed` when the other element has just taken over. A phone that refuses that one may let the first go on. */
function sound(changed = false) {
  const one = audio!;
  one.play().catch((e: unknown) => {
    if ((e as Error).name !== "NotAllowedError" || one !== audio) return;
    // No touch on this page allowed sound: then this device is not the one that plays.
    if (!changed || !sounding?.url) return stopHere();
    [audio, spare] = [spare, audio];
    audio!.src = sounding.url;
    hold();
    sound();
  });
}

/** The next song starts in the same moment, before anyone is asked: a locked phone may not wait for an answer. */
function onward() {
  if (!playing || !here.get()) return;
  const { id } = playing;
  if (after) load(after, 0);
  else { playing = null; audio!.pause(); show(); }
  void owe({ id: crypto.randomUUID(), kind: "go_past", subject: id });
}

/** Only a song Nora says is not there is passed over. Anything else is tried again from where it was. */
async function failed() {
  const entry = playing, at = Math.max(position(), start);
  if (!entry || !here.get()) return;
  const gone = await fetch(soundOf(entry.song), { headers: { Range: "bytes=0-1" } }).then((r) => r.status === 404, () => false);
  if (playing !== entry) return;
  if (gone) return onward();
  setTimeout(() => {
    if (playing !== entry || !here.get()) return;
    const paused = still;
    load(entry, at);
    // Paused meanwhile, it stays so.
    if (paused) { still = true; audio!.pause(); show(); }
  }, 3_000);
}

/** Does what the group's music says, where this device plays it. */
export function follow(m: Music) {
  if (here.get() !== m.unit || !audio || m.revision < revision) return;
  revision = m.revision;
  if (m.player?.device !== device) return quiet();
  // What was refused is not said again once her list has moved on from it, even if it comes to stand so later.
  const no = refused.get();
  if (no && (no.entry !== m.now?.song.id || no.paused !== m.now?.paused)) refused.set(null);
  if (owed.length) return;
  if (!m.now) {
    if (playing) { playing = null; audio.pause(); show(); }
    return;
  }
  const { song, played_seconds: at, paused } = m.now;
  if (song.id !== playing?.id) load(song, at);
  after = m.next[0] ?? null;
  if (after) void fetchAhead(after.song);
  still = paused;
  show();
  if (paused && !audio.paused) audio.pause();
  else if (!paused && audio.paused) sound();
}

/** Lets go of every sound, so that no key on a lock screen or a headset brings one back. */
function quiet() {
  here.set(null);
  playing = after = null;
  show();
  owed = [];
  owes();
  skipped = 0;
  clearInterval(timer);
  for (const a of [audio, spare]) if (a) { a.pause(); a.removeAttribute("src"); a.load(); }
  drop(ahead);
  drop(sounding);
  ahead = sounding = null;
  if (navigator.mediaSession) navigator.mediaSession.metadata = null;
}

/** Makes this the device that plays. It must be called by the touch itself, or an iPhone allows no sound. */
export async function playHere(unit: string, m: Music | null): Promise<boolean> {
  if (here.get() && here.get() !== unit) stopHere();
  if (!audio) {
    audio = make();
    spare = make();
    const keys = navigator.mediaSession;
    keys?.setActionHandler("play", () => { if (here.get() && playing) void audio!.play(); });
    keys?.setActionHandler("pause", () => audio!.pause());
    keys?.setActionHandler("nexttrack", skip);
  }
  whose = session.get().person;
  refused.set(null);
  // While it plays already, the second element holds the next song.
  if (!here.get()) { spare!.src = NOTHING; void spare!.play().catch(() => {}); }
  if (m?.now) load(m.now.song, m.now.played_seconds);
  else { audio.src = NOTHING; void audio.play().catch(() => {}); }
  const id = crypto.randomUUID();
  const list = (await change(unit, { id, kind: "play_on", subject: device }).catch(lost))?.list;
  // Who pressed may have signed out before the answer came.
  if (!list || session.get().person !== whose) return quiet(), false;
  here.set(unit);
  attempt(() => sessionStorage.setItem(PLAYED, device), undefined);
  begun = id;
  number = 0;
  revision = list.revision;
  clearInterval(timer);
  timer = setInterval(speak, EVERY);
  told(list);
  follow(list);
  // The sound may have been refused before the answer, when this was not yet the device that plays.
  if (audio.error) void failed();
  return true;
}

export function stopHere() {
  const unit = here.get();
  if (!unit) return;
  quiet();
  void tell(unit, { id: crypto.randomUUID(), kind: "stop_on", subject: device }).catch(lost);
}

// Nobody else's music goes on in the hands of whoever signs in next.
session.subscribe(() => { if (audio && session.get().person !== whose) quiet(); });
