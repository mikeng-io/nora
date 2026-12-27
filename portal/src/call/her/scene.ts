// Draws her in a call. It listens to whichever voice is heard, moves her body by it and puts one picture after another on the
// canvas; where nothing may move it draws one that stands still. It is loaded only once a call is open.
import { makeBody, type Weights } from "./body";
import type { Mood, Stage } from "./conduct";
import { bandsOf, BANDS, makeEar, RATE, SIZE, STEPS } from "./ear";
import { kit } from "./kit";
import { petals, VIEW, type Drawn } from "./petals";
import { makeWords, type Room } from "./words";

type Colour = [r: number, g: number, b: number];
const colour = (h: string) => [1, 3, 5].map((i) => (parseInt(h.slice(i, i + 2), 16) / 255) ** 2.2) as Colour;
/** Petal is Nora, indigo is the person who speaks to her, copper is something about to happen: the web app's own night colours. */
const LOOK: Record<Mood, Record<"deep" | "main" | "hot", Colour>> = {
  awake: { deep: colour("#63372F"), main: colour("#CC8571"), hot: colour("#FFC9A8") },
  listening: { deep: colour("#3A4461"), main: colour("#A1B7E8"), hot: colour("#CFE2FF") },
  thinking: { deep: colour("#884622"), main: colour("#F4A16D"), hot: colour("#FFC48E") },
  speaking: { deep: colour("#82493D"), main: colour("#F0907A"), hot: colour("#FFB88C") },
};
const MOODS = Object.keys(LOOK) as Mood[];

export type Given = {
  /** Draws one picture for each mood and no more. */
  still: boolean;
  /** The colour of the page behind her, as the browser writes one, so that her picture has no edge. */
  ground: string;
  now: () => { mood: Mood; seeking: boolean };
  /** The voice that is heard now, or none. */
  heard: () => AnalyserNode | null;
  /** What of the canvas something else lies over, in CSS pixels: above, below, and a corner at the top right. */
  covered: () => { top: number; foot: number; aside: { w: number; h: number } | null };
  /** The device can draw her no longer. */
  lost: () => void;
};
export type Scene = { stage: Stage; /** Draws the still picture anew, for another mood. */ again: () => void; end: () => void };

/** Null where the browser cannot draw her. */
export function scene(canvas: HTMLCanvasElement, given: Given): Scene | null {
  const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, powerPreference: "high-performance" });
  if (!gl) return null;
  const { still } = given, few = matchMedia("(pointer: coarse)").matches || Math.min(innerWidth, innerHeight) < 500, ground = given.ground.match(/[\d.]+/g)!.slice(0, 3).map((v) => +v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  const tools = kit(gl), her = petals(tools, few), { light } = tools;
  const ear = makeEar(), body = makeBody(ear), words = makeWords<Drawn>(her.cut);
  body.still = still;
  const voices = tools.picture(true);
  gl.texStorage2D(gl.TEXTURE_2D, 1, gl.R8, STEPS, BANDS);

  const wave = new Float32Array(SIZE), raw = new Float32Array(BANDS);
  const hear = () => { const from = given.heard(); if (!from) return null; from.getFloatTimeDomainData(wave); return bandsOf(wave, from.context.sampleRate, raw); };
  const w: Weights = { awake: 1, listening: 0, thinking: 0, speaking: 0 };
  let t = 0, seek = 0, form = still ? 1 : 0, lift = 0.1, room = 0.8, across = 1.3, yaw = 0, pitch = 0, owed = 0, sharp = 1;
  const drag = { yaw: 0, pitch: 0 }, lean = { yaw: 0, pitch: 0 };
  const ease = (dt: number, k: number) => (still ? 1 : 1 - Math.exp(-dt * k));

  const fit = () => {
    const r = Math.min(devicePixelRatio || 1, few ? 2.2 : 2) * sharp;
    canvas.width = Math.max(2, Math.round(canvas.clientWidth * r));
    canvas.height = Math.max(2, Math.round(canvas.clientHeight * r));
    light.size(canvas.width, canvas.height);
  };
  /** What is in sight round her, for the words to find a place where nothing lies over them. */
  const sight = (): Room => {
    const { clientWidth: cw, clientHeight: ch } = canvas, { top, foot, aside } = given.covered(), a = across * 0.96, k = (2 * a) / ch, side = (a * cw) / ch, high = a * (1 - lift) - (top + 12) * k;
    return { w: side, high, low: -a * (1 + lift) + (foot + 12) * k, aside: aside && [side - (aside.w + 12) * k, a * (1 - lift) - (aside.h + 12) * k] };
  };

  const step = (dt: number) => {
    const { mood, seeking } = given.now();
    t += dt;
    for (const m of MOODS) w[m] += ((m === mood ? 1 : 0) - w[m]) * ease(dt, 4.5);
    form += (1 - form) * ease(dt, 3.2);
    seek += ((seeking ? 1 : 0) - seek) * ease(dt, 5);
    words.step(dt);
    body.at = words.now && [words.now.x, words.now.y];
    body.step(dt, t, w, mood, seek);
  };
  const draw = (dt: number) => {
    const { fov, sway, tip, blur, keep, tall, fit: wide } = VIEW, { width, height, clientHeight } = canvas, f = 1 / Math.tan(fov);
    const share = Math.min(0.6, given.covered().foot / clientHeight), near = 1 - 0.8 * w.listening;
    lift += (share - lift) * ease(dt, 4);
    room += ((1 - share) * 0.96 - room) * ease(dt, 3);
    yaw += (lean.yaw - yaw) * ease(dt, 3);
    pitch += (lean.pitch - pitch) * ease(dt, 3);
    const turned = still ? 0 : (Math.sin(t * 0.23) * sway + yaw) * near + drag.yaw, tipped = tip + (still ? 0 : (Math.sin(t * 0.17) * 0.05 + pitch) * near + drag.pitch);
    const size = width < height ? tall : wide, least = Math.max(size[1] / room, size[0] / (width / height)), far = least * f * body.lean;
    across = least;
    const cy = Math.cos(turned), sy = Math.sin(turned), cp = Math.cos(tipped), sp = Math.sin(tipped);
    const R = [cy, 0, -sy], U = [-sy * sp, cp, -cy * sp], B = [sy * cp, sp, cy * cp];
    const mixed = (k: "deep" | "main" | "hot") => [0, 1, 2].map((i) => MOODS.reduce((sum, m) => sum + LOOK[m][k][i]! * w[m], 0)), deep = mixed("deep");
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, voices);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, STEPS, BANDS, gl.RED, gl.UNSIGNED_BYTE, ear.past);
    light.begin();
    her.draw({
      uView: [R[0]!, U[0]!, B[0]!, 0, R[1]!, U[1]!, B[1]!, 0, R[2]!, U[2]!, B[2]!, 0, 0, 0, -far, 1],
      uProj: [(f * height) / width, 0, 0, 0, 0, f, 0, 0, 0, -lift, -1.002, -1, 0, 0, -0.1, 0],
      uFace: [...R, ...U, ...B], uRes: [width, height], uLens: [far, blur], uPx: (f * height) / 2, T: t, uForm: form ** 1.3,
      uVoice: 0, uHead: ear.ticks - 1.5 + owed, uMood: [w.listening, w.thinking, w.speaking, ear.level],
      uDeep: deep, uMain: mixed("main"), uHot: mixed("hot").map((v) => v * 1.5),
    }, body, words, seek);
    light.end(still ? 0 : Math.exp(-dt / keep), {
      uBloom: 0.095, uSeed: Math.floor(t * 24) % 32, uGlow: deep.map((v) => v * (0.035 + 0.07 * ear.level + 0.02 * w.thinking)), uGround: ground, uMid: [0.5, 0.5 + lift / 2],
    });
  };

  // She comes to rest in her mood before the one picture is taken.
  const again = () => { for (let k = 0; k < 240; k++) step(1 / RATE); draw(1); };

  let asked = 0, last = performance.now(), slow = 0, seen = 0, hold: { x: number; y: number; far: number } | null = null, moved = 0;
  const frame = (at: number) => {
    asked = requestAnimationFrame(frame);
    const gap = (at - last) / 1_000, dt = Math.min(0.1, Math.max(0, gap));
    last = at;
    // Frames that keep coming late are drawn less sharply, never fewer.
    slow = gap > 0.021 && gap < 0.25 ? slow + 1 : Math.max(0, slow - 0.5);
    if (++seen > 90 && slow > 25 && sharp > 0.5) { sharp -= 0.17; slow = seen = 0; fit(); }
    for (owed = Math.min(owed + dt * RATE, 8); owed >= 1; owed--) ear.tick(hear());
    // Nobody moved for a while: she looks about by herself.
    if (moved && at - moved > 5_000) { body.look = body.near = null; lean.yaw = lean.pitch = 0; moved = 0; }
    if (!hold) { drag.yaw *= Math.exp(-dt * 0.8); drag.pitch *= Math.exp(-dt * 0.8); }
    step(dt);
    draw(dt);
  };

  // She looks at the hand, a tap on her is felt, and a drag looks round her.
  const spot = (e: PointerEvent): [number, number] => { const box = canvas.getBoundingClientRect(), k = (2 * across) / box.height; return [(e.clientX - box.x - box.width / 2) * k, (box.y + box.height / 2 - e.clientY) * k - lift * across]; };
  const left = new AbortController(), { signal } = left, keepIn = (v: number, most: number) => Math.max(-most, Math.min(most, v));
  if (!still) {
    canvas.addEventListener("pointermove", (e) => {
      const box = canvas.getBoundingClientRect(), x = (e.clientX - box.x) / box.width - 0.5, y = (e.clientY - box.y) / box.height - 0.5;
      moved = performance.now();
      body.look = [keepIn(x * 2, 1), keepIn(y * 2, 1)];
      body.near = spot(e);
      if (hold) {
        const dx = e.clientX - hold.x, dy = e.clientY - hold.y;
        hold = { x: e.clientX, y: e.clientY, far: hold.far + Math.abs(dx) + Math.abs(dy) };
        drag.yaw = keepIn(drag.yaw - dx * 0.006, 1.1);
        drag.pitch = keepIn(drag.pitch + dy * 0.005, 0.7);
      } else if (e.pointerType === "mouse") { lean.yaw = x * 0.35; lean.pitch = y * 0.2; }
    }, { signal });
    canvas.addEventListener("pointerdown", (e) => { hold = { x: e.clientX, y: e.clientY, far: 0 }; canvas.setPointerCapture(e.pointerId); }, { signal });
    canvas.addEventListener("pointerup", (e) => { const at = spot(e); if (hold && hold.far < 6 && Math.hypot(...at) < 1.05) body.poke(...at); hold = null; }, { signal });
    canvas.addEventListener("pointercancel", () => { hold = null; }, { signal });
  }
  const end = () => {
    cancelAnimationFrame(asked);
    sizes.disconnect();
    left.abort();
    gl.getExtension("WEBGL_lose_context")?.loseContext();
  };
  canvas.addEventListener("webglcontextlost", () => { end(); given.lost(); }, { signal });
  const sizes = new ResizeObserver(() => { fit(); if (still) again(); });
  sizes.observe(canvas);
  fit();
  if (still) again(); else asked = requestAnimationFrame(frame);

  return {
    again: () => { if (still) again(); }, end,
    stage: {
      gesture: body.gesture, drop: body.drop, close: still ? () => {} : body.close,
      seek: (list) => words.seek(still ? [] : list, sight()), found: (list) => words.found(still ? [] : list, sight()), take: words.take, letGo: words.drop,
    },
  };
}
