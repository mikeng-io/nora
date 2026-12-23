// The ribbon of fine threads behind every page. It is drawn as strips the graphics chip bends by
// itself, so the page does no work for it but say where the ribbon runs.
import { program, type Rgb } from "../map/gl";

/** Where the ribbon runs, in page pixels, and how it lies there. */
export type Pose = {
  /** The four points of the curve it follows. */
  line: [number, number][];
  /** Half its width at the start, the middle and the end. */
  wide: [number, number, number];
  /** How many half turns it makes along the way. */
  turns: number;
  /** How strongly it shows, and how much of its beginning is all copper. */
  shown: number; gilt: number;
  /** How far it goes with the page when that is scrolled: 1 where it is tied to something on it. */
  tied: number;
  /** What on the page it begins at. Of a ribbon on its way, what it came to last. */
  on?: Element | undefined;
};
export type Inks = { thread: Rgb; deep: Rgb; copper: Rgb };

const THREADS = 72;
const PARTS = 150;

const VERTEX = `
uniform vec2 size, line[4];
uniform vec3 wide, hand;
uniform vec4 lie; // turns, shown, gilt, drawn
uniform float time, px;
uniform vec3 thread, deep, copper;
out float across, core;
out vec4 tint;

float width(float u) { return u < .5 ? mix(wide.x, wide.y, smoothstep(0., .5, u)) : mix(wide.y, wide.z, smoothstep(.5, 1., u)); }
float roll(float u, float k) { return lie.x * u * 3.1416 + time * .11 + k * .8 + sin(u * 3.1 - time * .17) * .5; }

vec2 at(float u, float k) {
  float v = 1. - u;
  vec2 c = v*v*v*line[0] + 3.*v*v*u*line[1] + 3.*v*u*u*line[2] + u*u*u*line[3];
  vec2 d = 3.*v*v*(line[1]-line[0]) + 6.*v*u*(line[2]-line[1]) + 3.*u*u*(line[3]-line[2]);
  vec2 n = normalize(vec2(-d.y, d.x) + 1e-4);
  float w = width(u);
  float off = k * cos(roll(u, k)) + .16 * sin(u * 6. + time * .23 + k * 2.6) + .05 * sin(u * 15. - time * .31 + k * 9.);
  vec2 p = c + n * off * w;
  vec2 away = p - hand.xy;
  return p + away / (length(away) + 24.) * exp(-dot(away, away) / 15000.) * hand.z * 46.;
}

void main() {
  float u = float(gl_VertexID / 2) / ${PARTS}.;
  float side = float(gl_VertexID % 2) * 2. - 1.;
  float k = (float(gl_InstanceID) + .5) / ${THREADS}. * 2. - 1.;
  bool lit = gl_InstanceID % 24 == 11;
  vec2 p = at(u, k), q = at(u + .004, k);
  vec2 d = normalize(q - p + 1e-5);
  float thick = lit ? .85 : .5;
  float half_ = thick + 1. / px;
  p += vec2(-d.y, d.x) * side * half_;
  across = side * half_;
  core = thick;
  float face = .5 + .5 * sin(roll(u, k) + k * 1.4);
  float ends = smoothstep(0., .02, u + step(.5, lie.z)) * smoothstep(1., .9, u);
  float gone = smoothstep(lie.w, lie.w - .12, u);
  // Something on its way: a brightness that runs along the copper threads.
  float run = lit ? smoothstep(.12, 0., abs(fract(u - time * .035 + k * .5) - .5)) : 0.;
  float all = lie.z > 0. ? 1. - smoothstep(lie.z * .35, lie.z, u) : 0.;
  vec3 own = lit ? copper : mix(thread, deep, step(.72, fract(k * 7.31)) * .8);
  float strength = lit ? .55 + .45 * run : mix(.16, .62, face);
  tint = vec4(mix(own, copper, all), mix(strength, .8, all) * lie.y * ends * gone);
  tint.w *= 1. - .35 * abs(k) * float(!lit);
  gl_Position = vec4(p / size * 2. - 1., 0., 1.) * vec4(1., -1., 1., 1.);
}`;

const FRAGMENT = `
in float across, core;
in vec4 tint;
uniform float px;
out vec4 colour;
void main() {
  float a = tint.w * clamp((core - abs(across)) * px + .5, 0., 1.);
  colour = vec4(tint.rgb * a, a);
}`;

export function weaver(canvas: HTMLCanvasElement) {
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: false, depth: false, stencil: false, powerPreference: "low-power" });
  if (!gl) return null;
  const { p, at } = program(gl, VERTEX, FRAGMENT, ["size", "line", "wide", "hand", "lie", "time", "px", "thread", "deep", "copper"]);
  gl.useProgram(p);
  gl.bindVertexArray(gl.createVertexArray());
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
  return {
    ink(c: Inks) {
      for (const k of ["thread", "deep", "copper"] as const) gl.uniform3fv(at[k]!, c[k]);
    },
    fit(width: number, height: number, ratio: number) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.uniform2f(at.size!, width, height);
      gl.uniform1f(at.px!, ratio);
    },
    draw(pose: Pose, time: number, drawn: number, hand: [number, number, number]) {
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      if (pose.shown < 0.004) return;
      gl.uniform2fv(at.line!, pose.line.flat());
      gl.uniform3fv(at.wide!, pose.wide);
      gl.uniform4f(at.lie!, pose.turns, pose.shown, pose.gilt, drawn * 1.14);
      gl.uniform3fv(at.hand!, hand);
      gl.uniform1f(at.time!, time);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, (PARTS + 1) * 2, THREADS);
    },
  };
}

const flat = (p: Pose) => [...p.line.flat(), ...p.wide, p.turns, p.shown, p.gilt, p.tied];
/** The ribbon part of the way from one pose to another. */
export function between(from: Pose, to: Pose, by: number): Pose {
  const a = flat(from), b = flat(to);
  const n = a.map((v, i) => v + (b[i]! - v) * by);
  return {
    line: [[n[0]!, n[1]!], [n[2]!, n[3]!], [n[4]!, n[5]!], [n[6]!, n[7]!]],
    wide: [n[8]!, n[9]!, n[10]!], turns: n[11]!, shown: n[12]!, gilt: n[13]!, tied: n[14]!,
  };
}
export const far = (a: Pose, b: Pose) => Math.max(...flat(a).map((v, i) => Math.abs(v - flat(b)[i]!)));

/** One step on the way to a pose. To something new it eases as a whole; what it has come to it does not leave while that moves, as when the page makes room. */
export function onward(now: Pose, to: Pose, by: number): Pose {
  const next = between(now, to, by), on = far(next, to) < 1 ? to.on : now.on;
  return { ...next, on, ...(on && on === to.on && { line: [to.line[0]!, ...next.line.slice(1)] }) };
}
