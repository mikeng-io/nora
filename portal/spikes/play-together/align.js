// Chirps, and finding them again in what a microphone heard. Plain functions, so they are tried without a browser too.
export const LOW = 1800, HIGH = 6800, LONG = 0.06, SLOTS = 6, GAP = 0.7, ROUND = SLOTS * GAP, FIRST = 1, ROUNDS = 5;
export const TONES = FIRST + ROUND * ROUNDS + 1;
export function chirp(rate) {
  const n = Math.round(LONG * rate), out = new Float32Array(n);
  for (let i = 0; i < n; i++) { const t = i / rate; out[i] = Math.sin(2 * Math.PI * (LOW * t + (HIGH - LOW) * t * t / (2 * LONG))) * Math.sin(Math.PI * i / n) ** 0.5; }
  return out;
}
/** When a slot chirps in a round, in seconds of the file. */
export const at = (slot, round) => FIRST + round * ROUND + slot * GAP;
/** Where `tone` begins in `heard` from `from` to `to` (samples), the first arrival and not a later echo. */
export function find(heard, tone, from, to) {
  const n = tone.length; from = Math.max(0, Math.floor(from)); to = Math.min(heard.length - n, Math.ceil(to));
  if (to <= from) return null;
  const score = new Float32Array(to - from);
  for (let i = from; i < to; i++) { let s = 0, e = 1e-9; for (let j = 0; j < n; j++) { const h = heard[i + j]; s += h * tone[j]; e += h * h; } score[i - from] = Math.abs(s) / Math.sqrt(e); }
  let best = 0; for (let i = 0; i < score.length; i++) if (score[i] > score[best]) best = i;
  const usual = score.slice().sort()[score.length >> 1], top = score[best];
  // A wall can sound louder than the speaker: the earliest crest at least half as strong, up to 12 ms before.
  const back = Math.floor(0.2 * n); let first = best;
  for (let i = Math.max(1, best - back); i < best; i++) if (score[i] > top * 0.5 && score[i] >= score[i - 1] && score[i] >= score[i + 1]) { first = i; break; }
  let energy = 0; for (const v of tone) energy += v * v;
  return { at: from + first, sure: top / (usual + 1e-9), like: top / Math.sqrt(energy) };
}
export const median = (a) => { const s = [...a].sort((x, y) => x - y), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
/** Milliseconds each slot was late, from one recording. `zero` is the sample at which the file's second 0 should have been heard. */
export function late(heard, rate, zero, slots, rounds = [1, 2, 3, 4]) {
  const tone = chirp(rate), out = {};
  for (const slot of slots) {
    const seen = [];
    for (const r of rounds) { const want = zero + at(slot, r) * rate, hit = find(heard, tone, want - 0.3 * rate, want + 0.36 * rate); if (hit && hit.sure > 6 && hit.like > 0.12) seen.push({ ms: (hit.at - want) / rate * 1000, sure: hit.sure }); }
    if (seen.length >= 2) { const m = median(seen.map((s) => s.ms)); out[slot] = { ms: m, spread: Math.max(...seen.map((s) => Math.abs(s.ms - m))), heard: seen.length }; }
  }
  return out;
}
