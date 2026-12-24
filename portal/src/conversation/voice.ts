// Records a voice note. The microphone is asked for when somebody presses for it, and let go of as soon as it ends.
import type { MessageKey } from "../i18n";
import { onlyHere } from "../shell/onlyHere";
import { store } from "../shell/store";
import { bringFiles, giveSeat, keepSeat, type Limits } from "./files";
import { talk } from "./state";
import { unsent } from "./unsent";

type Voice = { on: boolean; seconds: number; /** Why there is no recording. */ why: MessageKey | null };
const OFF: Voice = { on: false, seconds: 0, why: null };
const now = store<Voice>(OFF);
/** The recording under way: how it ends, and whether what was said is kept. */
let ending: ((keep: boolean) => void) | null = null, asking = 0;
onlyHere(() => !!ending);

export const spelt = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds) % 60).padStart(2, "0")}`;
export const canRecord = () => typeof MediaRecorder !== "undefined" && !!navigator.mediaDevices?.getUserMedia;

async function start(limits: Limits) {
  if (ending) return;
  const mine = ++asking, { who } = unsent.get();
  now.set(OFF);
  keepSeat(mine);
  let heard: MediaStream;
  try {
    heard = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (e) {
    const { name } = e as Error;
    giveSeat(mine);
    if (mine === asking) now.set({ ...OFF, why: name === "NotAllowedError" || name === "SecurityError" ? "talk.voiceDenied" : name === "NotFoundError" ? "talk.voiceNone" : "talk.voiceFailed" });
    return;
  }
  const quiet = () => { giveSeat(mine); heard.getTracks().forEach((track) => track.stop()); };
  // They left, or closed the conversation, while the browser still asked.
  if (mine !== asking || ending || who !== unsent.get().who || !talk.open.get()) return quiet();
  let recorder: MediaRecorder;
  try {
    recorder = new MediaRecorder(heard);
    recorder.start(1_000);
  } catch {
    quiet();
    return now.set({ ...OFF, why: "talk.voiceFailed" });
  }
  const parts: Blob[] = [], began = Date.now();
  let kept = true, taken = 0;
  const timer = setInterval(() => {
    const seconds = (Date.now() - began) / 1_000;
    now.set({ on: true, seconds, why: null });
    if (limits.voice_seconds && seconds >= limits.voice_seconds) ending?.(true);
  }, 250);
  ending = (keep) => { kept = keep; if (recorder.state !== "inactive") recorder.stop(); };
  recorder.ondataavailable = ({ data }) => {
    parts.push(data);
    // It ends before it is larger than Nora takes, so that nothing that was said is lost.
    if ((taken += data.size) > limits.size * 0.98 && kept) ending?.(true);
  };
  recorder.onstop = () => {
    clearInterval(timer);
    quiet();
    ending = null;
    now.set(OFF);
    const type = (recorder.mimeType || parts[0]?.type || "audio/webm").split(";")[0]!;
    if (kept && taken && who === unsent.get().who) bringFiles([new File(parts, "", { type })], limits, true);
  };
  now.set({ on: true, seconds: 0, why: null });
}

const end = (keep: boolean) => { asking++; if (ending) ending(keep); else { keepSeat(0); now.set(OFF); } };
export const voice = { use: now.use, get: now.get, start, stop: () => end(true), drop: () => end(false) };

// Nothing is recorded where nobody sees that it is, and nothing of somebody who left is kept.
talk.open.subscribe(() => { if (!talk.open.get()) voice.stop(); });
let { who } = unsent.get();
unsent.subscribe(() => { if (unsent.get().who !== who) { ({ who } = unsent.get()); voice.drop(); } });
