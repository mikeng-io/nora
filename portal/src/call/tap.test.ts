import { beforeAll, expect, test, vi } from "vitest";

/** What the browser gives a piece of sound to: so many samples at once, in the device's own rate. */
type Tap = { process: (inputs: Float32Array[][]) => boolean; port: { postMessage: ReturnType<typeof vi.fn> } };
let Made: new () => Tap;
beforeAll(async () => {
  vi.stubGlobal("AudioWorkletProcessor", class { port = { postMessage: vi.fn() }; });
  vi.stubGlobal("registerProcessor", (_: string, made: new () => Tap) => { Made = made; });
  // @ts-expect-error it is no TypeScript, for the browser takes it as it stands
  await import("./tap.js");
});

/** Two seconds of a tone, as they are sent. */
function sent(rate: number, tone = 440) {
  vi.stubGlobal("sampleRate", rate);
  const tap = new Made(), wave = Float32Array.from({ length: rate * 2 }, (_, i) => 0.5 * Math.sin((2 * Math.PI * tone * i) / rate));
  for (let at = 0; at < wave.length; at += 128) expect(tap.process([[wave.subarray(at, at + 128)]])).toBe(true);
  return tap.port.postMessage.mock.calls.map(([data]) => new Int16Array(data as ArrayBuffer));
}

test.each([48_000, 44_100, 24_000, 16_000, 8_000])("two seconds heard at %i samples a second are sent as two seconds at 16,000", (rate) => {
  const pieces = sent(rate), all = pieces.flatMap((p) => [...p]);
  expect(pieces.every((p) => p.length === 640)).toBe(true);
  expect(Math.abs(all.length - 32_000)).toBeLessThanOrEqual(640);
  // As high as it was, and as loud: it crosses nothing twice for each swing.
  const crossed = all.filter((v, i) => i && v >= 0 !== all[i - 1]! >= 0).length / (all.length / 16_000);
  expect(Math.abs(crossed - 880)).toBeLessThan(10);
  expect(Math.max(...all) / 32_767).toBeCloseTo(0.5, 1);
});

test("a device that gives nothing for a moment is waited for", () => {
  vi.stubGlobal("sampleRate", 48_000);
  const tap = new Made();
  expect([tap.process([[]]), tap.process([[new Float32Array(128)]])]).toEqual([true, true]);
});
