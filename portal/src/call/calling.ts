// One call of this page, from the press that begins it to the last thing let go of. The parts say what they hear and see
// (./playback.ts, ./microphone.ts, ./camera.ts, ./line.ts); here it is one state that the page draws (./CallPage.tsx).
import { onlyHere } from "../shell/onlyHere";
import { store } from "../shell/store";
import { ownStorage, unsent } from "../conversation/unsent";
import { voice as note } from "../conversation/voice";
import { camera, type Camera } from "./camera";
import { conduct, type Conduct, type Mood } from "./her/conduct";
import { openLine, type Line } from "./line";
import type { FromPage, Offer, Reason, ToPage } from "./messages";
import { askForMicrophone, microphone, type Microphone } from "./microphone";
import { herVoice } from "./playback";

/** Why the browser gave no microphone or camera: its person or it said no, there is none, or it could not be used. */
export type Refusal = "denied" | "none" | "failed";
/** Why a call is over. `away`: the page was left, and the browser took the sound from it. */
export type End = Reason | "away";
type Said = Pick<Extract<ToPage, { type: "line" }>, "id" | "by" | "text" | "state">;
export type Call = {
  offer: Offer;
  /** Told what a call is, asked for the microphone, on the way to her, and with her. */
  step: "telling" | "asking" | "calling" | "open";
  refused: Refusal | null;
  mood: Mood; seeking: boolean;
  mic: boolean; micRefused: Refusal | null;
  /** Whether her voice is heard. */
  voice: boolean;
  /** The face they say who it is of, and how that stands: `member` and `unavailable` as she refused it. */
  who: { number: number; name: string; state: "asking" | "looking" | "missed" | "member" | "unavailable" } | null;
  camera: { view: HTMLVideoElement; back: boolean; turns: boolean } | null;
  /** It was pressed for and is not there yet. */
  coming: boolean;
  cameraRefused: Refusal | null;
  /** Where her voice can come out, where that can be chosen at all. */
  outputs: { id: string; name: string }[]; output: string;
  /** The newest lines, the oldest first. */
  said: Said[];
  view: Extract<ToPage, { type: "in_view" }> | null;
  /** The faces of the newest picture she looked at, to be drawn on it. */
  faces: Extract<ToPage, { type: "faces" }> | null;
  /** They said that the face she does not know is their own: she still looks, or did not find it. */
  me: "looking" | "missed" | null;
  /** What she sees to beside the call, by its id. */
  asked: Record<string, "waiting" | "answered" | "failed">;
  /** When it ends for being quiet, on this page's own clock. */
  quiet: number | null;
};

export const call = store<Call | null>(null);
/** How the last one ended, until that was read or another begins. */
export const ended = store<End | null>(null);
onlyHere(() => !!call.get());

/** Whether this browser can hold a call at all. */
export const canCall = () => typeof AudioWorkletNode !== "undefined" && typeof WebSocket !== "undefined" && !!navigator.mediaDevices?.getUserMedia;

/** Who hears a call was told on this device already. Another provider is told of anew. */
const TOLD = "call-told";
const told = (offer: Offer) => ownStorage.getItem(TOLD) === offer.provider;

/** How long the way to her may take, and how long the sound may be gone from a page that nobody looks at, in ms. */
const PATIENCE = 30_000, GONE = 5_000;
/** How long she may look for their face before it is said that she did not find it, in ms. */
const LOOKS = 8_000;
/** How many bytes may wait to leave this device before sound is left out, which is two seconds of it, and before a picture is. */
const LATE = 64_000, BUSY = 16_000;

const why = (e: unknown): Refusal => { const { name } = e as Error; return name === "NotAllowedError" || name === "SecurityError" ? "denied" : name === "NotFoundError" || name === "OverconstrainedError" ? "none" : "failed"; };
const put = (to: Partial<Call>) => { const now = call.get(); if (now) call.set({ ...now, ...to }); };

/** What a message changes of what is shown; how she holds herself is told by ./her/conduct.ts. */
export function shownBy(now: Call, message: ToPage, at = performance.now()): Partial<Call> {
  switch (message.type) {
    case "opened": return { step: "open" };
    case "line": {
      const { id, by, text, state } = message, line = { id, by, text, state }, had = now.said.some((l) => l.id === id);
      return { said: had ? now.said.map((l) => (l.id === id ? line : l)) : [...now.said, line].slice(-4) };
    }
    // One that was on its way when the camera went off tells of nobody any more.
    case "in_view": return now.camera ? { view: message, me: null, ...(message.status !== "ok" && { faces: null }) } : {};
    case "faces": return now.camera ? { faces: message, ...(now.who?.state === "looking" && message.faces.some((f) => f.by_caller && f.name === now.who!.name) && { who: null }) } : {};
    case "name_refused": return now.who?.state === "looking" ? { who: { ...now.who, state: message.reason } } : {};
    case "asked": return { asked: { ...now.asked, [message.id]: message.state } };
    case "quiet": return { quiet: message.ends_in_seconds === null ? null : at + message.ends_in_seconds * 1_000 };
    default: return {};
  }
}

type Parts = { ctx: AudioContext; left: AbortController; her: ReturnType<typeof herVoice>; conduct: Conduct; line?: Line; mic?: Microphone; camera?: Camera; /** How large the last picture was: it may still be on its way, and no word is lost for that. */ picture: number };
let parts: Parts | null = null, tries = 0, looksLate: ReturnType<typeof setTimeout> | undefined, whoLate: ReturnType<typeof setTimeout> | undefined;

/** Opens the page of a call. Where its person knows what a call is, it begins with the same press. */
export function begin(offer: Offer) {
  if (call.get()) return;
  // One microphone for one thing: a voice note that is being recorded ends, and is kept.
  note.stop();
  ended.set(null);
  call.set({
    offer, step: "telling", refused: null, mood: "awake", seeking: false, mic: true, micRefused: null, voice: true, camera: null, coming: false, cameraRefused: null,
    outputs: [], output: "default", said: [], view: null, faces: null, me: null, who: null, asked: {}, quiet: null,
  });
  if (told(offer)) void start();
}

/** Asks for the microphone and calls her. Nothing is waited for before the sound is begun, or a phone would keep it silent. */
export async function start() {
  const now = call.get();
  if (now?.step !== "telling") return;
  const ctx = new AudioContext(), left = new AbortController(), { signal } = left;
  // An iPhone else takes the page for a player, and gives her voice to the small loudspeaker or to none.
  const session = (navigator as { audioSession?: { type: string } }).audioSession;
  if (session) session.type = "play-and-record";
  void ctx.resume().catch(() => {});
  const asked = askForMicrophone(), turn = ++tries;
  put({ step: "asking", refused: null });
  let heard: MediaStream;
  try { heard = await asked; } catch (e) {
    void ctx.close();
    if (turn === tries) put({ step: "telling", refused: why(e) });
    return;
  }
  const silence = () => heard.getTracks().forEach((t) => t.stop());
  // They went back while the browser still asked.
  if (turn !== tries) { silence(); return void ctx.close(); }
  ownStorage.setItem(TOLD, now.offer.provider);
  const manner = conduct((mood, seeking) => put({ mood, seeking }));
  const mine: Parts = (parts = { ctx, left, picture: 0, conduct: manner, her: herVoice(ctx, (line, ms) => mine.line?.send({ type: "heard", line, ms: Math.min(ms, 3_600_000) }), manner.talks) });
  put({ step: "calling" });
  const every = setInterval(manner.tick, 50), late = setTimeout(() => { if (call.get()?.step === "calling") end("unavailable"); }, PATIENCE);
  signal.addEventListener("abort", () => { clearInterval(every); clearTimeout(late); });
  watch(mine);
  void findOutputs(mine);
  try {
    mine.mic = await microphone(ctx, heard, (sound) => send(sound), micLost);
    if (parts !== mine) { mine.mic.stop(); return; }
    const line = await openLine({ message: (m) => { if (parts === mine) take(m); }, sound: (s) => { if (parts === mine) mine.her.take(s); }, lost: () => { if (parts === mine) end("unavailable"); } });
    if (parts !== mine) return line.close();
    mine.line = line;
  } catch {
    silence();
    if (parts === mine) end("unavailable");
  }
}

/** Nothing goes before she is there. What cannot leave this device in time is not sent late. */
function send(what: ArrayBuffer | FromPage) {
  const now = call.get(), line = parts?.line;
  if (now?.step !== "open" || !line || (what instanceof ArrayBuffer && (!now.mic || line.waiting() > LATE + parts!.picture))) return;
  if (!(what instanceof ArrayBuffer) && what.type === "picture") parts!.picture = what.jpeg.length;
  line.send(what);
}

function take(message: ToPage) {
  const now = call.get(), { her, conduct } = parts!;
  if (!now) return;
  if (message.type === "ended") return end(message.reason);
  put(shownBy(now, message));
  switch (message.type) {
    case "opened": conduct.opened(); break;
    case "line": if (message.by === "nora") { her.line(message.id, message.state !== "open"); conduct.line(message.id, message.text); } break;
    case "speaking": conduct.speaking(message.on); if (message.on) her.stop(); break;
    case "stop": conduct.stopped(); her.stop(); break;
    case "looking": conduct.looking(message.id, message.words); break;
    case "looked": conduct.looked(message.id, message.outcome, message.words); break;
  }
}

/** Lets go of all of it and goes back. `reason` is null for one who hung up, for they know. */
function end(reason: End | null) {
  const was = parts;
  if (was) {
    // What was heard of her last words is told while the line is there.
    was.her.stop();
    was.camera?.end();
    was.left.abort();
    was.mic?.stop();
    was.line?.close();
    void was.ctx.close();
  }
  parts = null;
  tries++;
  clearTimeout(looksLate);
  clearTimeout(whoLate);
  call.set(null);
  ended.set(reason === "hung_up" ? null : reason);
}

export function hangUp() {
  if (parts) { parts.her.stop(); parts.camera?.off(); }
  send({ type: "hang_up" });
  end(null);
}

export const stay = () => { send({ type: "stay" }); put({ quiet: null }); };

/** The face she does not know is their own. She knows it for this call; what she then sees comes as any other view. */
export function thatsMe() {
  if (!parts || call.get()?.me === "looking") return;
  send({ type: "thats_me" });
  put({ me: "looking" });
  clearTimeout(looksLate);
  looksLate = setTimeout(() => { if (call.get()?.me === "looking") put({ me: "missed" }); }, LOOKS);
}

/** They pressed a face she does not know, to say who it is; null lets go of that. */
export function askWho(number: number | null) {
  clearTimeout(whoLate);
  put({ who: number === null ? null : { number, name: "", state: "asking" } });
}
/** What a name may be written with, as she takes it: nothing that could say more than a name does. */
export const asName = (typed: string) => typed.replace(/[^\p{L}\p{M}\p{N} '’.·-]/gu, "");
/** The face is that person's, for this call. Her marks then say so, or she says why not. */
export function itIs(typed: string) {
  const who = call.get()?.who, name = asName(typed).trim().replace(/ +/g, " ");
  if (!parts || !who || !/\p{L}/u.test(name)) return;
  put({ who: { ...who, name, state: "looking" } });
  clearTimeout(whoLate);
  whoLate = setTimeout(() => { const now = call.get()?.who; if (now?.state === "looking") put({ who: { ...now, state: "missed" } }); }, LOOKS);
  send({ type: "name_face", number: who.number, name });
}

const micLost = () => { parts?.mic?.stop(); if (parts) parts.mic = undefined; put({ mic: false, micRefused: "none" }); };
/** Off, no sound at all is sent. The device is kept, for asking anew would have a phone ask its person again. */
export async function turnMic(on: boolean) {
  const mine = parts;
  put({ mic: on, micRefused: null });
  if (!mine) return;
  if (mine.mic || !on) return mine.mic?.turn(on);
  try {
    const mic = await microphone(mine.ctx, await askForMicrophone(), (sound) => send(sound), micLost);
    if (parts !== mine || mine.mic) return mic.stop();
    mine.mic = mic;
    mic.turn(!!call.get()?.mic);
  } catch (e) { put({ mic: false, micRefused: why(e) }); }
}

export function turnVoice(on: boolean) { put({ voice: on }); parts?.her.turn(on); }

/** Off until it is pressed for. `back`: the one that looks away from its person. */
export async function turnCamera(on: boolean, back = false) {
  const mine = parts;
  if (!mine) return;
  mine.camera ??= camera(() => call.get()?.step === "open" && !!mine.line && mine.line.waiting() < BUSY, send, (camera) => put({ camera, coming: false, faces: null, ...(!camera && { view: null, me: null, who: null }) }));
  put({ cameraRefused: null, coming: on });
  if (!on) return mine.camera.off();
  try { await mine.camera.on(back); } catch (e) { put({ coming: false, cameraRefused: why(e) }); }
}

type Chooses = AudioContext & { setSinkId?: (id: string) => Promise<void> };
async function findOutputs({ ctx, left: { signal } }: Parts) {
  if (!("setSinkId" in ctx)) return;
  const look = async () => {
    const all = (await navigator.mediaDevices.enumerateDevices().catch(() => [])).filter((d) => d.kind === "audiooutput" && d.deviceId && d.label);
    if (signal.aborted) return;
    put({ outputs: all.map(({ deviceId: id, label: name }) => ({ id, name })), ...(!all.some((d) => d.deviceId === call.get()?.output) && { output: "default" }) });
  };
  navigator.mediaDevices.addEventListener("devicechange", look, { signal });
  await look();
}
export async function choose(output: string) {
  const was = call.get()?.output;
  put({ output });
  try { await (parts?.ctx as Chooses).setSinkId?.(output === "default" ? "" : output); } catch { put({ output: was }); }
}

/** Keeps the screen awake, and the call where the page is left, for as long as the browser leaves it its sound. */
function watch({ ctx, left: { signal } }: Parts) {
  let lamp: WakeLockSentinel | undefined, gone: ReturnType<typeof setTimeout> | undefined, since = 0;
  const light = async () => {
    if (lamp && !lamp.released) return;
    const lit = await navigator.wakeLock?.request("screen").catch(() => undefined);
    if (signal.aborted) void lit?.release(); else lamp = lit;
  };
  // A page that sleeps has no clock, so how long it was is asked once more as it wakes.
  const over = () => { if (since && performance.now() - since >= GONE) end("away"); };
  const look = () => {
    clearTimeout(gone);
    if (!document.hidden) { over(); since = 0; if (signal.aborted) return; void ctx.resume().catch(() => {}); return void light(); }
    if (ctx.state === "running") { since = 0; return; }
    since ||= performance.now();
    gone = setTimeout(over, GONE);
  };
  void light();
  document.addEventListener("visibilitychange", look, { signal });
  ctx.addEventListener("statechange", look, { signal });
  // The page is closed or leaves for another.
  addEventListener("pagehide", hangUp, { signal });
  signal.addEventListener("abort", () => { clearTimeout(gone); void lamp?.release(); });
}

/** What the drawing of her needs of the call (./her/scene.ts). */
export const herself = {
  conduct: () => parts?.conduct,
  /** The voice that is heard now: hers, or what the microphone hears while she does not think. */
  heard: () => (parts?.her.talking ? parts.her.level : parts?.conduct.mood === "thinking" || !call.get()?.mic ? null : parts?.mic?.level ?? null),
};

/** How their own picture stands beside her, whether the words are shown and whether all that is measured is, as this device was told last. */
export const OWN = ["beside", "corner", "hidden"] as const;
export type Own = (typeof OWN)[number];
const VIEW = "call-own", WORDS = "call-words", NERD = "call-nerd";
export const kept = {
  own: (): Own => OWN.find((o) => o === ownStorage.getItem(VIEW)) ?? "corner",
  words: () => ownStorage.getItem(WORDS) !== "no",
  nerd: () => ownStorage.getItem(NERD) === "yes",
  setOwn: (own: Own) => ownStorage.setItem(VIEW, own),
  setNerd: (on: boolean) => ownStorage.setItem(NERD, on ? "yes" : "no"),
  setWords: (on: boolean) => ownStorage.setItem(WORDS, on ? "yes" : "no"),
};

// Nobody's call goes on once they have left.
let { who } = unsent.get();
unsent.subscribe(() => { if (unsent.get().who !== who) { ({ who } = unsent.get()); if (call.get()) hangUp(); } });
