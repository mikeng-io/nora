// What her body hears. Every sound, hers or the person's, becomes 32 bands from low to high, 60 times a second, and the last four
// seconds are kept: she asks how loud a band was some time ago, which is how a sound can travel along her petals.
export const BANDS = 32, STEPS = 256, RATE = 60, SIZE = 1_024;

const re = new Float32Array(SIZE), im = new Float32Array(SIZE), hann = new Float32Array(SIZE), flip = new Uint16Array(SIZE);
for (let i = 0; i < SIZE; i++) {
  hann[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (SIZE - 1));
  for (let b = 0; b < 10; b++) flip[i]! |= ((i >> b) & 1) << (9 - b);
}

/** How loud each band of `SIZE` samples is, 0 to 1, by a Fourier transform in place. */
export function bandsOf(wave: Float32Array, rate: number, out: Float32Array): Float32Array {
  for (let i = 0; i < SIZE; i++) { re[flip[i]!] = (wave[i] || 0) * hann[i]!; im[i] = 0; }
  for (let n = 2; n <= SIZE; n *= 2) {
    const h = n / 2, w = -Math.PI / h;
    for (let k = 0; k < h; k++) {
      const c = Math.cos(w * k), s = Math.sin(w * k);
      for (let i = k; i < SIZE; i += n) {
        const j = i + h, x = re[j]! * c - im[j]! * s, y = re[j]! * s + im[j]! * c;
        re[j] = re[i]! - x; im[j] = im[i]! - y; re[i]! += x; im[i]! += y;
      }
    }
  }
  const edge = (b: number) => (90 * (7_200 / 90) ** (b / BANDS)) / (rate / SIZE);
  for (let b = 0; b < BANDS; b++) {
    const from = Math.floor(edge(b)), to = Math.min(SIZE / 2, Math.max(from, edge(b + 1)));
    let most = 0;
    for (let i = from; i <= to; i++) most = Math.max(most, Math.hypot(re[i]!, im[i]!));
    // High sounds carry less power for the same loudness to the ear, so they are lifted.
    const db = 20 * Math.log10(most / (SIZE / 4) + 1e-7) + b * 0.5;
    out[b] = Math.min(1, Math.max(0, (db + 50) / 47)) ** 1.9;
  }
  return out;
}

export type Ear = ReturnType<typeof makeEar>;
export function makeEar() {
  let slow = 0, peak = 0.6;
  const ear = {
    now: new Float32Array(BANDS),
    /** The last `STEPS` ticks of each band, as a picture that the drawing looks things up in. */
    past: new Uint8Array(STEPS * BANDS),
    ticks: 0,
    level: 0,
    soft: 0,
    /** The last strong syllable. */
    beat: { at: -9, big: 0 },
    /** One sixtieth of a second of sound; null in silence. */
    tick(raw: Float32Array | null) {
      let sum = 0;
      for (let b = 0; b < BANDS; b++) peak = Math.max(peak, raw ? raw[b]! : 0);
      peak = Math.max(0.5, peak * 0.9994);
      const col = ear.ticks % STEPS;
      for (let b = 0; b < BANDS; b++) {
        const v = raw ? raw[b]! / peak : 0, n = ear.now[b]!, to = n + (v - n) * (v > n ? 0.65 : 0.24);
        ear.now[b] = to; sum += to;
        ear.past[b * STEPS + col] = Math.min(255, to * 330);
      }
      const loud = Math.min(1, Math.max(0, sum / BANDS - 0.05) * 2.8);
      ear.level += (loud - ear.level) * (loud > ear.level ? 0.55 : 0.32);
      ear.soft += (ear.level - ear.soft) * 0.07;
      // A syllable begins where the sound rises above what it has just been.
      if (loud - slow > 0.13 && ear.ticks - ear.beat.at * RATE > 9) ear.beat = { at: ear.ticks / RATE, big: Math.min(1, (loud - slow) * 2.4) };
      slow += (loud - slow) * 0.12;
      ear.ticks++;
    },
  };
  return ear;
}
