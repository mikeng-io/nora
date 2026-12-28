import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { camera, fitted } from "./camera";
import type { FromPage } from "./messages";

let hidden = false, tracks: { stop: ReturnType<typeof vi.fn>; muted: boolean; onended: (() => void) | null; getSettings: () => object }[], many: number, faces: string | undefined, refuse: string | null, asked: MediaStreamConstraints[];
beforeEach(() => {
  vi.useFakeTimers();
  hidden = false; tracks = []; many = 2; faces = undefined; refuse = null; asked = [];
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  vi.spyOn(HTMLVideoElement.prototype, "videoWidth", "get").mockReturnValue(1_280);
  vi.spyOn(HTMLVideoElement.prototype, "videoHeight", "get").mockReturnValue(720);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: () => {} } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockImplementation(function (this: HTMLCanvasElement) { return `data:image/jpeg;base64,${btoa(`${this.width}x${this.height}`)}`; });
  vi.stubGlobal("navigator", { mediaDevices: {
    getUserMedia: async (what: MediaStreamConstraints) => {
      asked.push(what);
      if (refuse) throw Object.assign(new Error(), { name: refuse });
      const back = (what.video as MediaTrackConstraints).facingMode === "environment", track = { stop: vi.fn(), muted: false, onended: null, getSettings: () => (faces ? { facingMode: back ? "environment" : "user" } : {}) };
      tracks.push(track);
      return { getTracks: () => [track], getVideoTracks: () => [track] };
    },
    enumerateDevices: async () => Array.from({ length: many }, () => ({ kind: "videoinput" })),
  } });
});
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function one(ready = true) {
  const sent: FromPage[] = [], told: unknown[] = [], state = { ready };
  const c = camera(() => state.ready, (m) => sent.push(m), (now) => told.push(now && { back: now.back, turns: now.turns }));
  return { c, sent, told, state, kinds: () => sent.map((m) => m.type) };
}

test("a picture is at most 768 on its longer side, keeps its shape, and is never made larger", () => {
  expect([fitted(1_280, 720), fitted(720, 1_280), fitted(320, 240)]).toEqual([[768, 432], [432, 768], [320, 240]]);
});

test("while it is on, one picture goes a second; off, it says so and lets the device go", async () => {
  const { c, sent, told, kinds } = one();
  await c.on();
  await vi.advanceTimersByTimeAsync(3_100);
  expect(kinds()).toEqual(["picture", "picture", "picture", "picture"]);
  expect(sent[0]).toEqual({ type: "picture", jpeg: btoa("768x432") });
  c.off();
  await vi.advanceTimersByTimeAsync(3_000);
  expect(kinds().slice(4)).toEqual(["camera_off"]);
  expect([tracks[0]!.stop.mock.calls.length, told.at(-1)]).toEqual([1, null]);
});

test("nothing goes from a page that nobody looks at, and who was in view is past; it goes on when they come back", async () => {
  const { c, kinds } = one();
  await c.on();
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  await vi.advanceTimersByTimeAsync(5_000);
  expect(kinds()).toEqual(["picture", "camera_off"]);
  hidden = false;
  await vi.advanceTimersByTimeAsync(1_000);
  expect(kinds()).toEqual(["picture", "camera_off", "picture"]);
});

test("before she is on the line no picture goes, and nothing went off that was never shown", async () => {
  const { c, state, kinds } = one(false);
  await c.on();
  await vi.advanceTimersByTimeAsync(2_000);
  c.off();
  expect(kinds()).toEqual([]);
  state.ready = true;
  await c.on();
  expect(kinds()).toEqual(["picture"]);
});

test("a phone with two can turn round, and gives one back before it asks for the other; a desk with two cannot", async () => {
  const desk = one();
  await desk.c.on();
  expect(desk.told).toEqual([{ back: false, turns: false }]);
  faces = "user";
  const phone = one();
  await phone.c.on();
  await phone.c.on(true);
  expect(phone.told).toEqual([{ back: false, turns: true }, { back: true, turns: true }]);
  expect([tracks[1]!.stop.mock.calls.length, asked.at(-1)]).toEqual([1, { video: { facingMode: "environment", width: { ideal: 1_280 } } }]);
});

test("switched off while the browser still asks, it stays off", async () => {
  const { c, told, kinds } = one(), on = c.on();
  c.off();
  await on;
  await vi.advanceTimersByTimeAsync(2_000);
  expect([tracks[0]!.stop.mock.calls.length, told, kinds()]).toEqual([1, [], []]);
});

test("refused, it says why; taken away, it is off", async () => {
  const { c, told, kinds } = one();
  refuse = "NotAllowedError";
  await expect(c.on()).rejects.toThrow();
  refuse = null;
  await c.on();
  tracks[0]!.onended!();
  expect([told.at(-1), kinds()]).toEqual([null, ["picture", "camera_off"]]);
});

test("who one camera showed is past once the other is on", async () => {
  faces = "user";
  const { c, kinds } = one();
  await c.on();
  await c.on(true);
  expect(kinds()).toEqual(["picture", "camera_off", "picture"]);
});
