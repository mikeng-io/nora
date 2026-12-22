// This device as the one that plays. The sound is a plain audio element that belongs to no page,
// so it goes on while the person looks at something else or locks the screen.
import { proposed, soundOf } from "../api/proposed";
import { session } from "../shell/session";
import { store } from "../shell/store";
import type { Do, Music, Song } from "./queue";

/** Whether this device plays. */
export const here = store(false);
/** This page of this device, for as long as it is open. */
export const device = crypto.randomUUID();

const EVERY = 2_000;
/** A moment of nothing: an iPhone lets a page start a sound later only on an element a touch has started once. */
const NOTHING = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";

let audio: HTMLAudioElement | null = null;
/** A second element that holds the next song ready. An iPhone takes seconds to open even a song it already has. */
let spare: HTMLAudioElement | null = null;
let playing: Song | null = null;
let after: Song | null = null;
/** What this device did by itself and Nora has not answered yet, in order. Until she has, her list is behind this device. */
let owed: Do[] = [];
let telling = false;
/** The next song, whole on this device before its turn, so that it follows without a silence. `again` is when it may be asked for once more. */
type Whole = { track: string; url: string | null; again: number };
let ahead: Whole | null = null;
/** Between which seconds a song is heard. The silence at its two ends is not played. */
const heard = new Map<string, { from: number; to: number }>();
/** The whole song that sounds now, if it was held before its turn. */
let sounding: Whole | null = null;
let turn = 0, start = 0, spoke = 0, timer: ReturnType<typeof setInterval> | undefined, whose: string | null = null;
/** Whether the list has the song paused, so that only what a person does on this device is told. */
let still = false;
let told: (m: Music) => void = () => {};

/** Where what Nora answers goes, besides here. */
export function onTold(l: (m: Music) => void) {
  told = l;
}

/** Where the song is on this device. */
export const position = () => (audio && playing ? audio.currentTime : 0);

/** Asks for a change, and does here what the answer says. */
export async function tell(d: Do): Promise<Music | null> {
  const { payload } = await proposed.musicTell(d);
  if (payload) { told(payload); follow(payload); }
  return payload;
}

/** Tells what this device did by itself, again and again until Nora has answered. */
async function owe(d?: Do) {
  if (d) owed.push(d);
  if (telling) return;
  telling = true;
  for (let first = owed[0]; first; first = owed[0]) {
    const { payload } = await proposed.musicTell(first).catch(() => ({ payload: null }));
    if (!payload || owed[0] !== first) break;
    owed.shift();
    told(payload);
    follow(payload);
  }
  telling = false;
}

/** Says where it is, and hears in the answer what the others did. It is said from the sound's own clock, which a locked phone keeps running. */
function speak() {
  if (!here.get() || Date.now() - spoke < EVERY - 100) return;
  spoke = Date.now();
  if (owed.length) void owe();
  else void tell({ do: "heard", device, song: playing?.id ?? "", at: position() });
}

function make(): HTMLAudioElement {
  const a = new Audio();
  a.preload = "auto";
  // The two change places, so each listens only while it is the one that sounds.
  const on = (what: string, then: () => void) => a.addEventListener(what, () => { if (a === audio) then(); });
  on("timeupdate", () => { if (playing && a.currentTime >= (heard.get(playing.track)?.to ?? Infinity)) onward(); else speak(); });
  a.addEventListener("loadedmetadata", () => {
    const from = a === audio ? start : heard.get(ahead?.track ?? "")?.from ?? 0;
    if (from > 0) a.currentTime = from;
  });
  on("ended", onward);
  // Paused or resumed from the lock screen, a headset or a phone call: the others are told.
  on("pause", () => { if (here.get() && playing && a.paused && !a.ended && !still) { still = true; void owe({ do: "pause", device }); } });
  on("play", () => { if (here.get() && playing && !a.paused && still) { still = false; void owe({ do: "resume", device }); } });
  on("error", () => void failed());
  return a;
}

async function listen(track: string) {
  if (heard.has(track)) return;
  const { payload } = await proposed.musicLevels(track).catch(() => ({ payload: null }));
  if (payload) heard.set(track, { from: payload.from, to: payload.to });
}

/** Fetches the next song. One that cannot be fetched is asked for again after a while, and when its turn comes. */
async function fetchAhead(track: string) {
  if (ahead?.track === track && Date.now() < ahead.again) return;
  drop(ahead);
  const mine: Whole = (ahead = { track, url: null, again: Infinity });
  const [whole] = await Promise.all([fetch(soundOf(track)).then((r) => (r.ok ? r.blob() : null)).catch(() => null), listen(track)]);
  if (ahead !== mine) return;
  if (!whole) { mine.again = Date.now() + 10_000; return; }
  mine.url = URL.createObjectURL(whole);
  hold();
}
function hold() {
  if (!ahead?.url) return;
  spare!.src = ahead.url;
  spare!.load();
}
function drop(one: Whole | null) {
  if (one?.url) URL.revokeObjectURL(one.url);
}

function load(song: Song, at: number) {
  playing = song;
  after = null;
  const from = heard.get(song.track)?.from ?? 0;
  start = at > 1 ? Math.max(at, from) : from;
  void listen(song.track);
  still = false;
  const was = sounding;
  sounding = ahead?.track === song.track && ahead.url ? ahead : null;
  if (sounding) {
    ahead = null;
    [audio, spare] = [spare, audio];
    spare!.pause();
    if (Math.abs(audio!.currentTime - start) > 0.05) audio!.currentTime = start;
  } else audio!.src = soundOf(song.track);
  drop(was);
  sound(!!sounding);
  if (navigator.mediaSession) navigator.mediaSession.metadata = new MediaMetadata({ title: song.title, artist: song.by ?? "" });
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
  else { playing = null; audio!.pause(); }
  void owe({ do: "past", song: id });
}

/** Only a song Nora says is not there is passed over. Anything else is tried again from where it was. */
async function failed() {
  const song = playing, at = Math.max(position(), start);
  if (!song || !here.get()) return;
  const gone = await fetch(soundOf(song.track), { headers: { Range: "bytes=0-1" } }).then((r) => r.status === 404, () => false);
  if (playing !== song) return;
  if (gone) return onward();
  setTimeout(() => { if (playing === song && here.get()) load(song, at); }, 3_000);
}

/** Does what the group's music says, where this device plays it. */
export function follow(m: Music) {
  if (!here.get() || !audio || m.turn < turn) return;
  turn = m.turn;
  if (m.player?.device !== device) return quiet();
  if (owed.length) return;
  if (!m.now) {
    if (playing) { playing = null; audio.pause(); }
    return;
  }
  const { song, at, paused } = m.now;
  if (song.id !== playing?.id) load(song, at);
  after = m.next[0] ?? null;
  if (after) void fetchAhead(after.track);
  still = paused;
  if (paused && !audio.paused) audio.pause();
  else if (!paused && audio.paused) sound();
}

/** Lets go of every sound, so that no key on a lock screen or a headset brings one back. */
function quiet() {
  here.set(false);
  playing = after = null;
  owed = [];
  clearInterval(timer);
  for (const a of [audio, spare]) if (a) { a.pause(); a.removeAttribute("src"); a.load(); }
  drop(ahead);
  drop(sounding);
  ahead = sounding = null;
  if (navigator.mediaSession) navigator.mediaSession.metadata = null;
}

/** Makes this the device that plays. It must be called by the touch itself, or an iPhone allows no sound. */
export async function playHere(m: Music | undefined): Promise<boolean> {
  if (!audio) {
    audio = make();
    spare = make();
    const keys = navigator.mediaSession;
    keys?.setActionHandler("play", () => { if (here.get() && playing) void audio!.play(); });
    keys?.setActionHandler("pause", () => audio!.pause());
    keys?.setActionHandler("nexttrack", onward);
  }
  whose = session.get().person;
  // While it plays already, the second element holds the next song.
  if (!here.get()) { spare!.src = NOTHING; void spare!.play().catch(() => {}); }
  if (m?.now) load(m.now.song, m.now.at);
  else { audio.src = NOTHING; void audio.play().catch(() => {}); }
  const { payload } = await proposed.musicTell({ do: "play_here", device });
  // Who pressed may have signed out before the answer came.
  if (!payload || session.get().person !== whose) return quiet(), false;
  here.set(true);
  turn = payload.turn;
  clearInterval(timer);
  timer = setInterval(speak, EVERY);
  told(payload);
  follow(payload);
  return true;
}

export function stopHere() {
  if (!here.get()) return;
  quiet();
  void tell({ do: "stop_here", device });
}

// Nobody else's music goes on in the hands of whoever signs in next.
session.subscribe(() => { if (audio && session.get().person !== whose) quiet(); });
