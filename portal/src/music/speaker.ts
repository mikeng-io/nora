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
/** The song this device went on from by itself. An answer sent before Nora heard of it still names it. */
let past: string | null = null;
/** The next song, whole on this device before its turn, so that it follows without a silence. */
type Whole = { track: string; url: string | null };
let ahead: Whole | null = null;
/** The whole song that sounds now, if it was held before its turn. */
let sounding: Whole | null = null;
let turn = 0, start = 0, spoke = 0, timer: ReturnType<typeof setInterval> | undefined, whose: string | null = null;
let retried = false;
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

/** Says where it is, and hears in the answer what the others did. It is said from the sound's own clock, which a locked phone keeps running. */
function speak() {
  if (!here.get() || Date.now() - spoke < EVERY - 100) return;
  spoke = Date.now();
  void tell({ do: "heard", device, song: playing?.id ?? "", at: position() });
}

function make(): HTMLAudioElement {
  const a = new Audio();
  a.preload = "auto";
  // The two change places, so each listens only while it is the one that sounds.
  const on = (what: string, then: () => void) => a.addEventListener(what, () => { if (a === audio) then(); });
  on("timeupdate", speak);
  on("loadedmetadata", () => { if (start > 1) a.currentTime = start; });
  on("ended", onward);
  // Paused or resumed from the lock screen, a headset or a phone call: the others are told.
  on("pause", () => { if (here.get() && playing && !a.ended) void tell({ do: "pause" }); });
  on("play", () => { if (here.get() && playing) void tell({ do: "resume" }); });
  on("error", () => void failed());
  return a;
}

/** Fetches the next song. One that cannot be fetched is asked for again when its turn comes. */
async function fetchAhead(track: string) {
  if (ahead?.track === track) return;
  drop(ahead);
  const mine: Whole = (ahead = { track, url: null });
  const whole = await fetch(soundOf(track)).then((r) => (r.ok ? r.blob() : null), () => null);
  if (ahead !== mine) return;
  if (!whole) { ahead = null; return; }
  spare!.src = mine.url = URL.createObjectURL(whole);
  spare!.load();
}
function drop(one: Whole | null) {
  if (one?.url) URL.revokeObjectURL(one.url);
}

function load(song: Song, at: number) {
  playing = song;
  after = null;
  start = at;
  retried = false;
  const was = sounding;
  sounding = ahead?.track === song.track && ahead.url ? ahead : null;
  if (sounding) {
    ahead = null;
    [audio, spare] = [spare, audio];
    spare!.pause();
    if (at > 1) audio!.currentTime = at;
  } else audio!.src = soundOf(song.track);
  drop(was);
  sound();
  if (navigator.mediaSession) navigator.mediaSession.metadata = new MediaMetadata({ title: song.title, artist: song.by ?? "" });
}

function sound() {
  const one = audio!;
  one.play().catch((e: unknown) => {
    if ((e as Error).name !== "NotAllowedError" || one !== audio) return;
    // Refused with the screen off, perhaps, where the element that sounded until now may go on.
    if (sounding?.url && one.src === sounding.url && !retried) {
      retried = true;
      [audio, spare] = [spare, audio];
      audio!.src = sounding.url;
      sound();
    } else stopHere(); // No touch on this page allowed sound: then this device is not the one that plays.
  });
}

/** The next song starts in the same moment, before anyone is asked: a locked phone may not wait for an answer. */
function onward() {
  if (!playing) return;
  const { id } = playing;
  past = id;
  if (after) load(after, 0);
  else { playing = null; audio!.pause(); }
  void tell({ do: "past", song: id });
}

/** A song that cannot be had is passed over. When Nora is what cannot be reached, it is tried again from where it was. */
async function failed() {
  const song = playing, at = Math.max(position(), start);
  if (!song || !here.get()) return;
  const refused = await fetch(soundOf(song.track), { method: "HEAD" }).then((r) => !r.ok, () => false);
  if (playing !== song) return;
  if (refused) return onward();
  setTimeout(() => { if (playing === song && here.get()) load(song, at); }, 3_000);
}

/** Does what the group's music says, where this device plays it. */
export function follow(m: Music) {
  if (!here.get() || !audio || m.turn < turn) return;
  turn = m.turn;
  if (m.player?.device !== device) return quiet();
  if (!m.now) {
    if (playing) { playing = null; audio.pause(); }
    return;
  }
  const { song, at, paused } = m.now;
  if (song.id === past) return;
  if (song.id !== playing?.id) load(song, at);
  after = m.next[0] ?? null;
  if (after) void fetchAhead(after.track);
  if (paused && !audio.paused) audio.pause();
  else if (!paused && audio.paused) sound();
}

function quiet() {
  here.set(false);
  playing = after = null;
  clearInterval(timer);
  audio?.pause();
  drop(ahead);
  ahead = null;
}

/** Makes this the device that plays. It must be called by the touch itself, or an iPhone allows no sound. */
export async function playHere(m: Music | undefined): Promise<boolean> {
  if (!audio) {
    audio = make();
    spare = make();
    const keys = navigator.mediaSession;
    keys?.setActionHandler("play", () => void audio!.play());
    keys?.setActionHandler("pause", () => audio!.pause());
    keys?.setActionHandler("nexttrack", onward);
  }
  past = null;
  spare!.src = NOTHING;
  void spare!.play().catch(() => {});
  if (m?.now) load(m.now.song, m.now.at);
  else { audio.src = NOTHING; void audio.play().catch(() => {}); }
  whose = session.get().person;
  const { payload } = await proposed.musicTell({ do: "play_here", device });
  if (!payload) return quiet(), false;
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
session.subscribe(() => { if (here.get() && session.get().person !== whose) quiet(); });
