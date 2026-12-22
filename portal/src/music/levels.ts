// How loud a song is from low to high, all along it. It is worked out before the song is played:
// a phone that passes the sound itself through an analyser may fall silent when its screen locks.

/** The middle of each band, in hertz. */
export const BANDS = [60, 130, 260, 520, 1000, 2000, 3800, 7000];
/** How many times a second it is measured. */
export const RATE = 25;

/** One byte for each band, RATE times a second. Each band is measured against its own loud moments, so a quiet one still shows. */
export function levels(sound: Float32Array, perSecond: number): Uint8Array<ArrayBuffer> {
  const hop = Math.round(perSecond / RATE);
  const frames = Math.floor(sound.length / hop);
  const out = new Uint8Array(frames * BANDS.length);
  BANDS.forEach((hz, b) => {
    // A resonator that lets one band through (the usual second-order band pass, an octave wide).
    const w = (2 * Math.PI * hz) / perSecond, alpha = Math.sin(w) / 2.8;
    const g = alpha / (1 + alpha), c1 = (2 * Math.cos(w)) / (1 + alpha), c2 = (alpha - 1) / (1 + alpha);
    let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
    const loud = new Float32Array(frames);
    for (let f = 0; f < frames; f++) {
      let sum = 0;
      for (let i = f * hop; i < (f + 1) * hop; i++) {
        const x = sound[i]!, y = g * (x - x2) + c1 * y1 + c2 * y2;
        x2 = x1; x1 = x; y2 = y1; y1 = y;
        sum += y * y;
      }
      loud[f] = Math.sqrt(sum / hop);
    }
    const full = loud.toSorted()[Math.floor(frames * 0.98)] || 1;
    // What is far below anything one could hear stays at nothing.
    if (full > 1e-4) loud.forEach((v, f) => { out[f * BANDS.length + b] = Math.min(255, (v / full) * 255); });
  });
  return out;
}

/** The bands at a moment of the song, each from 0 to 1, written into `into`. */
export function levelsAt(all: Uint8Array, seconds: number, into: Float32Array) {
  const n = BANDS.length, at = Math.max(0, seconds * RATE), f = Math.floor(at), part = at - f;
  for (let b = 0; b < n; b++) into[b] = ((all[f * n + b] ?? 0) * (1 - part) + (all[(f + 1) * n + b] ?? 0) * part) / 255;
}

/** How a song sounds: its loudness, and between which seconds it is heard at all. Many begin or end in seconds of silence. */
export type Loudness = { levels: Uint8Array<ArrayBuffer>; from: number; to: number };

/** How much quieter than its loud moments a song is where nobody hears it: 45 dB. */
const UNHEARD = 10 ** (-45 / 20);

export function loudness(sound: Float32Array, perSecond: number): Loudness {
  const hop = Math.round(perSecond / RATE), whole = sound.length / perSecond;
  const loud = Float32Array.from({ length: Math.floor(sound.length / hop) }, (_, f) => {
    let sum = 0;
    for (let i = f * hop; i < (f + 1) * hop; i++) sum += sound[i]! ** 2;
    return Math.sqrt(sum / hop);
  });
  const full = loud.toSorted()[Math.floor(loud.length * 0.98)] ?? 0;
  const heard = (v: number) => v > full * UNHEARD;
  const first = loud.findIndex(heard), last = loud.findLastIndex(heard);
  // A song that is silent throughout keeps its whole length.
  const ends = first < 0 ? { from: 0, to: whole } : { from: first / RATE, to: Math.min(whole, (last + 1) / RATE) };
  return { levels: levels(sound, perSecond), ...ends };
}
