import { vi } from "vitest";

/** A sound card for tests, whose clock goes on only when it is told to. A piece ends when the clock passes it, as the browser's does. */
export function fakeSound(rate = 48_000) {
  const playing = new Set<{ from: number; to: number; node: Node; ended: boolean }>();
  class Node {
    gain = { value: 1, setTargetAtTime: vi.fn((v: number) => { this.gain.value = v; }) };
    fftSize = 0;
    buffer: { duration: number } | null = null;
    onended: (() => void) | null = null;
    connect(to: unknown) { return to; }
    disconnect() {}
    start(at: number) { playing.add({ from: at, to: at + this.buffer!.duration, node: this, ended: false }); }
    stop() { for (const p of playing) if (p.node === this) playing.delete(p); }
  }
  const ctx = {
    currentTime: 0, outputLatency: 0, baseLatency: 0, state: "running", sampleRate: rate, destination: new Node(),
    createAnalyser: () => new Node(), createGain: () => new Node(), createBufferSource: () => new Node(), createMediaStreamSource: () => new Node(),
    createBuffer: (_: number, length: number, of: number) => { const data = new Float32Array(length); return { duration: length / of, getChannelData: () => data }; },
    audioWorklet: { addModule: vi.fn(async () => {}) },
    resume: vi.fn(async () => {}), close: vi.fn(async () => {}), addEventListener: vi.fn(),
  };
  return {
    ctx: ctx as unknown as AudioContext & typeof ctx,
    /** When each piece that still sounds begins and ends. */
    pieces: () => [...playing].map(({ from, to }) => [from, to] as const),
    pass(seconds: number) {
      ctx.currentTime += seconds;
      for (const p of [...playing]) if (p.to <= ctx.currentTime + 1e-9) { playing.delete(p); p.node.onended?.(); }
    },
  };
}
/** So many seconds of her sound. */
export const herSound = (seconds: number) => new Int16Array(Math.round(seconds * 24_000)).fill(1_000).buffer;
