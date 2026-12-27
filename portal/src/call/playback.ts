// Her voice: pieces of sound played one after another without a gap, and how much of each line really came out. What the record
// keeps of a line is what was played of it, so that is measured on the clock of the sound and never guessed from what arrived.
import { SIZE } from "./her/ear";
import { HER_RATE } from "./messages";

/** How long the first piece waits, in seconds, so that a late second one leaves no hole. */
const LEAD = 0.14;
/** How long nothing may play before she counts as silent, in ms, and before a line that nobody has ended counts as over. */
const SILENT = 260, OVER = 1_500;

type Piece = { at: number; long: number; node: AudioBufferSourceNode };
/** `whole`: no more words of it come. `past`: seconds of the pieces that ended. `told`: the last that was told of it, in ms. */
type Said = { id: string; whole: boolean; past: number; pieces: Set<Piece>; told: number | null; timer?: ReturnType<typeof setTimeout> };

/** `tell` hears how much of a line came out, `talks` when she begins and ends to be heard. */
export function herVoice(ctx: AudioContext, tell: (line: string, ms: number) => void, talks: (on: boolean) => void) {
  const level = ctx.createAnalyser(), loud = ctx.createGain();
  level.fftSize = SIZE;
  // Listened to before it is made silent: she moves with her voice also where it is switched off.
  level.connect(loud).connect(ctx.destination);
  let lines: Said[] = [], now: Said | null = null, next = 0, talking = false, silent: ReturnType<typeof setTimeout> | undefined;
  /** Lines that are done with: whatever still comes of them is neither played nor told of. */
  const gone = new Set<string>();

  const played = (said: Said) => {
    const at = ctx.currentTime - (ctx.outputLatency || ctx.baseLatency || 0);
    return Math.round(1_000 * [...said.pieces].reduce((sum, p) => sum + Math.min(p.long, Math.max(0, at - p.at)), said.past));
  };
  const say = (said: Said) => {
    clearTimeout(said.timer);
    const ms = played(said);
    if (ms !== said.told) tell(said.id, (said.told = ms));
    if (said !== now) { lines = lines.filter((l) => l !== said); gone.add(said.id); }
  };
  /** Told at once when the line has ended, and after a while when only its sound has: more of it may come, and then more is told. */
  const look = (said: Said) => {
    clearTimeout(said.timer);
    if (said.pieces.size) return;
    if (said.whole && said.past) say(said);
    else if (said.whole || said.past) said.timer = setTimeout(() => say(said), OVER);
  };
  const hush = () => { clearTimeout(silent); if (talking) talks((talking = false)); };

  return {
    level,
    get talking() { return talking; },
    /** A line of hers, whenever something of it changed. The sound that follows is of the newest one. */
    line(id: string, whole: boolean) {
      if (gone.has(id)) return;
      let said = lines.find((l) => l.id === id);
      if (!said) {
        const before = now;
        lines.push((said = now = { id, whole, past: 0, pieces: new Set(), told: null }));
        if (before && !before.whole) { before.whole = true; look(before); }
      }
      said.whole ||= whole;
      look(said);
    },
    /** A piece of her sound. What belongs to no line could never be told of, so it is not played. */
    take(data: ArrayBuffer) {
      const said = now, pcm = new Int16Array(data, 0, data.byteLength >> 1);
      if (!said || !pcm.length) return;
      const sound = ctx.createBuffer(1, pcm.length, HER_RATE), to = sound.getChannelData(0);
      for (let i = 0; i < pcm.length; i++) to[i] = pcm[i]! / 32_768;
      const node = ctx.createBufferSource();
      node.buffer = sound;
      node.connect(level);
      if (next < ctx.currentTime + 0.02) next = ctx.currentTime + LEAD;
      const piece: Piece = { at: next, long: sound.duration, node };
      node.start(next);
      next += sound.duration;
      clearTimeout(said.timer);
      clearTimeout(silent);
      said.pieces.add(piece);
      node.onended = () => {
        said.pieces.delete(piece);
        said.past += piece.long;
        look(said);
        clearTimeout(silent);
        if (!lines.some((l) => l.pieces.size)) silent = setTimeout(hush, SILENT);
      };
      if (!talking) talks((talking = true));
    },
    /** Ends her sound now and lets go of what is left, after telling what was heard of each line. */
    stop() {
      now = null;
      for (const said of lines) {
        say(said);
        for (const { node } of said.pieces) { node.onended = null; node.stop(); }
      }
      next = 0;
      hush();
    },
    turn(on: boolean) { loud.gain.setTargetAtTime(on ? 1 : 0, ctx.currentTime, 0.015); },
  };
}
