import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { fakeSound, herSound } from "./fakeSound";
import type { Listener } from "./line";
import type { FromPage, Offer, ToPage } from "./messages";

const OFFER: Offer = { id: "call", provider: "Example", knows_faces: true, quiet_seconds: 30, longest_seconds: 600 };
let sound: ReturnType<typeof fakeSound>, to: Listener, sent: (FromPage | ArrayBuffer)[], closed: number, waiting: number, hidden: boolean, refuse: string | null, mics: { track: { enabled: boolean; stop: ReturnType<typeof vi.fn>; lost?: () => void }; port: { onmessage: ((e: { data: ArrayBuffer }) => void) | null } }[];
let lineFails: boolean;
vi.mock("./line", () => ({ openLine: async (listener: Listener) => {
  if (lineFails) throw new Error("no line");
  to = listener;
  return { send: (what: FromPage | ArrayBuffer) => sent.push(what), waiting: () => waiting, close: () => { closed++; } };
} }));
vi.mock("./tap.js?url&no-inline", () => ({ default: "/tap.js" }));

let calling: typeof import("./calling");
beforeEach(async () => {
  vi.useFakeTimers();
  vi.resetModules();
  localStorage.clear();
  sound = fakeSound(); sent = []; closed = 0; waiting = 0; hidden = false; refuse = null; mics = []; lineFails = false;
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  vi.stubGlobal("AudioContext", function () { return sound.ctx; });
  vi.stubGlobal("AudioWorkletNode", class { port = mics.at(-1)!.port; connect(node: unknown) { return node; } disconnect() {} });
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: async () => {
    if (refuse) throw Object.assign(new Error(), { name: refuse });
    const track = { muted: false, getSettings: () => ({}), enabled: true, stop: vi.fn(), addEventListener: (_: string, l: () => void) => { track.lost = l; }, removeEventListener: () => { track.lost = undefined; }, lost: undefined as (() => void) | undefined };
    mics.push({ track, port: { onmessage: null } });
    return { getTracks: () => [track], getAudioTracks: () => [track], getVideoTracks: () => [track] };
  } } });
  const { unsent } = await import("../conversation/unsent");
  unsent.set({ ...unsent.get(), who: "person-you" });
  calling = await import("./calling");
});
afterEach(() => { calling.hangUp(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const settle = () => vi.advanceTimersByTimeAsync(0);
const says = (message: ToPage) => to.message(message);
const spoken = () => mics.at(-1)!.port.onmessage?.({ data: new ArrayBuffer(1_280) });
const told = () => sent.filter((m): m is FromPage => !(m instanceof ArrayBuffer));
async function opened() {
  calling.begin(OFFER);
  void calling.start();
  await settle();
  says({ type: "opened" });
}

test("before the first call on a device it is told who hears it, and the microphone is not asked for", async () => {
  calling.begin(OFFER);
  await settle();
  expect([calling.call.get()?.step, mics.length]).toEqual(["telling", 0]);
  await calling.start();
  expect(calling.call.get()?.step).toBe("calling");
  calling.hangUp();
  calling.begin(OFFER);
  await settle();
  expect(calling.call.get()?.step).toBe("calling");
  calling.hangUp();
  // Another provider was never told of.
  calling.begin({ ...OFFER, provider: "Another" });
  expect(calling.call.get()?.step).toBe("telling");
});

test("a microphone that is refused leaves the page where it can be asked for again", async () => {
  refuse = "NotAllowedError";
  calling.begin(OFFER);
  await calling.start();
  expect(calling.call.get()).toMatchObject({ step: "telling", refused: "denied" });
  refuse = null;
  await calling.start();
  expect(calling.call.get()).toMatchObject({ step: "calling", refused: null });
});

test("one who went back while the browser still asked is not heard", async () => {
  calling.begin(OFFER);
  const asked = calling.start();
  calling.hangUp();
  await asked;
  expect([calling.call.get(), mics[0]!.track.stop.mock.calls.length, sound.ctx.close.mock.calls.length]).toEqual([null, 1, 1]);
});

test("no sound goes before she is there, none while the microphone is off, and none late", async () => {
  calling.begin(OFFER);
  await calling.start();
  spoken();
  expect(sent).toEqual([]);
  says({ type: "opened" });
  spoken();
  expect(sent).toHaveLength(1);
  await calling.turnMic(false);
  spoken();
  mics[0]!.track.enabled = true; // even if the device went on
  spoken();
  expect(sent).toHaveLength(1);
  await calling.turnMic(true);
  spoken();
  waiting = 1_000_000;
  spoken();
  expect(sent).toHaveLength(2);
});

test("a picture that is still on its way costs no word of theirs", async () => {
  await opened();
  Object.defineProperty(navigator.mediaDevices, "enumerateDevices", { configurable: true, value: async () => [] });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  vi.spyOn(HTMLVideoElement.prototype, "videoWidth", "get").mockReturnValue(640);
  vi.spyOn(HTMLVideoElement.prototype, "videoHeight", "get").mockReturnValue(480);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: () => {} } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue(`data:image/jpeg;base64,${"A".repeat(120_000)}`);
  await calling.turnCamera(true);
  expect(told().map((m) => m.type)).toEqual(["picture"]);
  waiting = 125_000;
  mics[0]!.port.onmessage!({ data: new ArrayBuffer(1_280) });
  expect(sent.filter((m) => m instanceof ArrayBuffer)).toHaveLength(1);
  // And no other picture goes on top of it.
  await vi.advanceTimersByTimeAsync(3_000);
  expect(told()).toHaveLength(1);
});

test("stopped, her sound ends at once and what was heard of the line is told", async () => {
  await opened();
  says({ type: "line", id: "a", by: "nora", text: "Three so far", state: "open" });
  to.sound(herSound(2));
  sound.pass(0.14 + 0.5);
  says({ type: "stop" });
  expect([told(), sound.pieces()]).toEqual([[{ type: "heard", line: "a", ms: 500 }], []]);
});

test("hung up, it says what was heard of her last words and that it ends, and lets everything go", async () => {
  await opened();
  says({ type: "line", id: "a", by: "nora", text: "Three so far", state: "open" });
  to.sound(herSound(2));
  sound.pass(1.14);
  calling.hangUp();
  expect(told()).toEqual([{ type: "heard", line: "a", ms: 1_000 }, { type: "hang_up" }]);
  expect([closed, mics[0]!.track.stop.mock.calls.length, sound.ctx.close.mock.calls.length, calling.call.get(), calling.ended.get()]).toEqual([1, 1, 1, null, null]);
});

test.each(["quiet", "too_long", "replaced", "stopped", "unavailable"] as const)("ended for being %s, it goes back and keeps why until the next call", async (reason) => {
  await opened();
  says({ type: "ended", reason });
  expect([calling.call.get(), calling.ended.get(), closed, mics[0]!.track.stop.mock.calls.length]).toEqual([null, reason, 1, 1]);
  calling.begin(OFFER);
  expect(calling.ended.get()).toBeNull();
});

test("a line that breaks, never comes about or never brings her ends the call as one that could not go on", async () => {
  await opened();
  to.lost();
  expect(calling.ended.get()).toBe("unavailable");
  lineFails = true;
  calling.begin(OFFER);
  await settle();
  expect([calling.call.get(), calling.ended.get(), mics.at(-1)!.track.stop.mock.calls.length > 0]).toEqual([null, "unavailable", true]);
  lineFails = false;
  calling.begin(OFFER);
  await settle();
  await vi.advanceTimersByTimeAsync(29_000);
  expect(calling.call.get()?.step).toBe("calling");
  await vi.advanceTimersByTimeAsync(2_000);
  expect(calling.ended.get()).toBe("unavailable");
});

test("left while the browser keeps its sound, the call goes on; without it for a while, it ends", async () => {
  await opened();
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  await vi.advanceTimersByTimeAsync(60_000);
  expect(calling.call.get()?.step).toBe("open");
  sound.ctx.state = "interrupted";
  document.dispatchEvent(new Event("visibilitychange"));
  await vi.advanceTimersByTimeAsync(3_000);
  hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  expect(sound.ctx.resume).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(calling.call.get()?.step).toBe("open");
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  await vi.advanceTimersByTimeAsync(6_000);
  expect([calling.call.get(), calling.ended.get()]).toEqual([null, "away"]);
});

test("a microphone that is taken away is off and says so, and is asked for anew when it is switched on", async () => {
  await opened();
  mics[0]!.track.lost!();
  expect(calling.call.get()).toMatchObject({ mic: false, micRefused: "none" });
  await calling.turnMic(true);
  expect([mics.length, calling.call.get()?.mic]).toEqual([2, true]);
  spoken();
  expect(sent).toHaveLength(1);
});

test("a press keeps a quiet call", async () => {
  await opened();
  says({ type: "quiet", ends_in_seconds: 10 });
  expect(calling.call.get()!.quiet! - performance.now()).toBeCloseTo(10_000, -2);
  calling.stay();
  expect([told(), calling.call.get()?.quiet]).toEqual([[{ type: "stay" }], null]);
});

test("a line is one however often it is told, and who was in view is not told of without a camera", async () => {
  await opened();
  says({ type: "line", id: "a", by: "person", text: "Who", state: "open" });
  says({ type: "line", id: "a", by: "person", text: "Who is coming?", state: "settled" });
  says({ type: "in_view", status: "ok", names: ["Mei"], others: 0, may_be_you: false });
  expect(calling.call.get()).toMatchObject({ said: [{ id: "a", text: "Who is coming?", state: "settled" }], view: null });
});

test("that a face is theirs is said once, until she knows it or did not find it", async () => {
  await opened();
  calling.thatsMe();
  calling.thatsMe();
  expect([told(), calling.call.get()?.me]).toEqual([[{ type: "thats_me" }], "looking"]);
  vi.advanceTimersByTime(8_000);
  expect(calling.call.get()?.me).toBe("missed");
  expect(calling.shownBy({ ...calling.call.get()!, camera: {} as never }, { type: "in_view", status: "ok", names: ["Ines"], others: 0, may_be_you: false }).me).toBeNull();
});

test("nobody's call goes on once they have left", async () => {
  await opened();
  const { unsent } = await import("../conversation/unsent");
  unsent.set({ ...unsent.get(), who: null });
  expect([calling.call.get(), told()]).toEqual([null, [{ type: "hang_up" }]]);
});
