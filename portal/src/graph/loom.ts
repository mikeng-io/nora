// Draws the graph on the graphics chip: every line is a strip that the chip bends by itself, so
// looking elsewhere or moving through time costs the page a few numbers and not a new drawing.
import { instances, program, type Instances, type Rgb } from "../map/gl";
import type { Pose } from "../thread/strands";
import type { Eye } from "./eye";

/** The colours lines and marks are drawn in, by their place in the palette; people's own hues follow. */
export const INK = { thread: 0, indigo: 1, copper: 2, petal: 3, paper: 4, shade: 5, person: 6 } as const;
/** Whoever comes after these has the plain thread. */
export const MOST_PEOPLE = 96;
/** How a line runs: up to what rests on it, over to what ended it, or out to nothing. */
export const WAY = { rise: 0, arch: 1, loose: 2 } as const;
export const SHAPE = { stitch: 0, bead: 1, knot: 2, button: 3 } as const;

/** Floats of a line: both ends (day, height, depth), the first with when it appears and the last with how thick it is; inks, way and slack; then, where it is lit, its ends on the page and how it shows. */
const LINE = [4, 4, 4, 4, 4];
/** Floats of a mark: where it is and when it appears; shape, ink, size and how sure; when it ends; then, where it is lit, its place on the page and how it shows. */
const MARK = [4, 4, 1, 4];
const size = (of: number[]) => of.reduce((a, b) => a + b, 0);
export const lineSize = size(LINE), markSize = size(MARK);

const EYE = `
uniform vec4 eye, turn, frame; // day, px a day, a height and a lane; yaw and tilt as cos and sin; middle, page
uniform float moment, zoom, px, fade, off, time;
uniform vec2 wind; // how far all of it is still wound up, and the first day
uniform vec2 span; // the day it is now, and the one it is woven from
uniform vec3 inks[${INK.person + MOST_PEOPLE}];
vec3 see(vec3 p) {
  vec3 v = vec3((p.x - eye.x) * eye.y, p.yz * eye.zw);
  float across = v.x * turn.x + v.z * turn.y, back = v.z * turn.x - v.x * turn.y;
  float up = v.y * turn.z + back * turn.w, far = back * turn.z - v.y * turn.w;
  float w = max(.12, 1. + far / off);
  return vec3(frame.x + across / w, frame.y - up / w, w);
}
/** What is far is pale, and what is too near to look at is gone. */
float air(float w) { return mix(.14, 1., exp(-max(0., w - 1.) * .7)) * smoothstep(.3, .5, w); }
/** The oldest unwinds first. */
float held(float day) { return wind.x <= 0. ? 0. : smoothstep(0., 1., wind.x * 2.4 - clamp(day / wind.y, 0., 1.) * 1.4); }
/** What is older is woven on from its near side, over so many pixels. */
float woven(float day, float over) { return clamp((day - span.y) * eye.y / over, 0., 1.); }
vec4 onPage(vec2 p) { return vec4(p / frame.zw * 2. - 1., 0., 1.) * vec4(1., -1., 1., 1.); }`;

const lineShader = (parts: number) => `
layout(location=0) in vec4 a;
layout(location=1) in vec4 b;
layout(location=2) in vec4 look; // inks, way, slack
layout(location=3) in vec4 ends;
layout(location=4) in vec4 how; // led to the page, strength, drawn, pluck
${EYE}
uniform vec2 pose[4];
uniform vec3 lie; // half widths of the ribbon
uniform float shade;
out float across, core, along;
out vec4 tint;

vec3 way(float u) {
  vec3 d = b.xyz - a.xyz, p = a.xyz, q = b.xyz;
  if (look.z < .5) { p += vec3(d.x * .05, d.y * .6 - look.w * .06, d.z * .06); q -= vec3(d.x * .4, d.y * .1 + look.w * .14, d.z * .4); }
  else if (look.z < 1.5) { float lift = min(.62, .05 + .085 * sqrt(max(0., d.x))); p += vec3(d.x * .04, lift, d.z * .1); q += vec3(-d.x * .02, a.y - b.y + lift, 0.); }
  else { p += vec3(d.x * .5, .06, 0.); q += vec3(-d.x * .1, .1, 0.); }
  float v = 1. - u;
  return v*v*v*a.xyz + 3.*v*v*u*p + 3.*v*u*u*q + u*u*u*b.xyz;
}
/** Between two places on the page: across it, or bowed to the side where one is under the other. */
vec2 led(float u) {
  vec2 d = ends.zw - ends.xy;
  float reach = abs(d.x) < 12. ? -min(34., abs(d.y) * .4) : abs(d.x) * .5;
  vec2 p = ends.xy + vec2(reach, 0.), q = ends.zw - vec2(abs(d.x) < 12. ? -reach : reach, 0.);
  float v = 1. - u;
  return v*v*v*ends.xy + 3.*v*v*u*p + 3.*v*u*u*q + u*u*u*ends.zw;
}
float luck(float n) { return fract(sin(n * 12.9898 + a.x * 78.233 + b.z * 3.7) * 43758.5453); }
/** Where it lies while it is one of the threads of the ribbon behind the pages. */
vec2 wound(float u) {
  float k = (floor(luck(1.) * 72.) + .5) / 36. - 1., v = 1. - u;
  vec2 c = v*v*v*pose[0] + 3.*v*v*u*pose[1] + 3.*v*u*u*pose[2] + u*u*u*pose[3];
  vec2 d = 3.*v*v*(pose[1]-pose[0]) + 6.*v*u*(pose[2]-pose[1]) + 3.*u*u*(pose[3]-pose[2]);
  vec2 n = normalize(vec2(-d.y, d.x) + 1e-4);
  float w = u < .5 ? mix(lie.x, lie.y, smoothstep(0., .5, u)) : mix(lie.y, lie.z, smoothstep(.5, 1., u));
  return c + n * w * (k * cos(6.6 * u + time * .11 + k * .8) + .16 * sin(u * 6. + time * .23 + k * 2.6));
}
float back; bool open;
vec3 at(float u) {
  vec3 w = way(u);
  // The shadow lies on the ground, further off the higher the thread is.
  if (shade > 0.) w = vec3(w.x + w.y * 26. / eye.y, 0., w.z + w.y * 2.2);
  vec3 p = see(w);
  float slack = u * (1. - u) * 4.;
  if (open) p.xy += vec2(sin(time * .8 + luck(4.) * 6.3 + u * 2.4), .4 * sin(time * .6 + luck(5.) * 6.3)) * slack * 3.2 / p.z;
  p.xy = mix(p.xy, led(u), how.x);
  p.xy += how.w * sin(u * 3.1416) * sin(u * 9.4 + time * 46.) * vec2(5., 2.);
  if (back > 0.) p.xy = mix(p.xy, wound(luck(3.) * .78 + u * .22), back);
  return p;
}
void main() {
  float u = float(gl_VertexID / 2) / ${parts}.;
  float side = float(gl_VertexID % 2) * 2. - 1.;
  back = held(a.x);
  bool arch = look.z > .5;
  // An arch is in the air until the day it lands, and has only come as far as the moment shown.
  open = arch && moment < b.x - .0005;
  float drawn = arch ? step(a.w, moment) : clamp((moment - a.w) * eye.y / 60. + 1., 0., 1.);
  drawn *= woven(a.x, 60.);
  u = min(u, drawn * how.z);
  vec3 p = at(u), q = at(u + .012);
  if (open && moment < span.x && way(u).x > moment) p.z = 99.;
  vec2 d = normalize(q.xy - p.xy + vec2(1e-5));
  float flat_ = max(how.x, back);
  float thick = b.w * mix(zoom / p.z, 1.25, flat_) * .5;
  if (shade > 0.) thick = thick * 1.3 + 1.4 / p.z;
  // One that has come too near to look at takes no room, or a few of them would cover the page.
  float close = max(flat_, smoothstep(.3, .5, p.z));
  float wide = close > 0. ? thick * close + 1. / px : 0.;
  p.xy += vec2(-d.y, d.x) * side * wide;
  across = side * wide; core = thick * close;
  along = u * mix(420., length(ends.zw - ends.xy), how.x);
  vec3 own = mix(inks[int(look.x)], inks[int(look.y)], smoothstep(.05, .72, u));
  float strength = how.y;
  if (open) {
    // Something on its way: a light that runs along what has not come down yet.
    float run = smoothstep(.13, 0., abs(fract(u - time * .09 + luck(6.)) - .5));
    own = mix(inks[${INK.copper}], inks[${INK.paper}], run * .42);
    strength = max(strength, min(.9, strength * 1.8));
  }
  float seen = fade * step(p.z, 50.) * step(.001, drawn * how.z);
  tint = shade > 0. ? vec4(inks[${INK.shade}], shade * air(p.z) * seen * (1. - back)) : vec4(own, strength * mix(air(p.z), 1., flat_) * mix(1., .5, back) * seen);
  gl_Position = onPage(p.xy);
}`;

const LINE_FRAGMENT = `
in float across, core, along;
in vec4 tint;
uniform float px, shade;
out vec4 colour;
void main() {
  if (shade > 0.) { colour = vec4(tint.rgb, 1.) * tint.w * max(0., 1. - across * across / (core * core + .01)); return; }
  // A line thinner than a dot is drawn fainter instead. A thick one shows how it is twisted.
  float a = tint.w * clamp((core - abs(across)) * px + .5, 0., 1.) * min(1., core * px * 2.);
  float side = clamp(across / max(core, .01), -1., 1.), thick = smoothstep(.8, 1.5, core);
  float ply = abs(sin(along / core * .62 + asin(side) * .8)), hair = sin(along * 5. + side * 7.) * smoothstep(2.2, 3.6, core);
  float groove = .5 + .62 * smoothstep(0., .55, ply), round_ = 1. - .42 * side * side + .16 * (1. - side) * (1. - side * side);
  vec3 c = tint.rgb * mix(1., groove * round_ * (1. - .07 * hair), thick);
  colour = vec4(c * a, a);
}`;

const MARK_VERTEX = `
layout(location=0) in vec4 at;
layout(location=1) in vec4 look; // shape, ink, size, sure
layout(location=2) in float end;
layout(location=3) in vec4 lit; // place on the page, how far led there, strength
${EYE}
uniform vec4 only; // how much each shape shows
out vec2 spot;
out float shape, sure, big, strength;
out vec3 own;
void main() {
  vec3 p = see(at.xyz), q = see(at.xyz + vec3(6. / eye.y, 0., 0.));
  float near = p.z, back = held(at.x);
  p.xy = mix(p.xy, lit.xy, lit.z);
  float grown = clamp((moment - at.w) * eye.y / 40. + 1., 0., 1.) * woven(at.x, 40.);
  shape = look.x; sure = look.w;
  bool open = shape > 2.5 && moment < end - .0005;
  big = look.z * mix(zoom / near, 1., lit.z) * grown * (open ? 1.45 : 1.);
  vec2 d = shape < .5 ? normalize(q.xy - p.xy + vec2(1e-5, 0.)) : vec2(1., 0.);
  vec2 corner = vec2(gl_VertexID % 2, gl_VertexID / 2) * 2. - 1.;
  spot = corner * (big + 1.5);
  own = inks[open ? ${INK.copper} : int(look.y)];
  if (shape > 2.5) sure = open ? 1. : 0.;
  strength = lit.w * mix(air(near), 1., lit.z) * step(at.w, moment) * fade * (1. - back) * only[int(shape)];
  if (strength > .002) p.xy += d * spot.x + vec2(-d.y, d.x) * spot.y;
  gl_Position = onPage(p.xy);
}`;

const MARK_FRAGMENT = `
in vec2 spot;
in float shape, sure, big, strength;
in vec3 own;
uniform float px;
uniform vec3 inks[${INK.person + MOST_PEOPLE}];
out vec4 colour;
float cover(float d) { return clamp(.5 - d * px, 0., 1.); }
void main() {
  float r = length(spot), a = cover(r - big);
  vec3 c = own, hole = inks[${INK.paper}];
  if (shape < .5) {
    float thin = max(.5, big * .3);
    a = cover(length(vec2(max(0., abs(spot.x) - big + thin), spot.y)) - thin) * min(1., big * px);
  } else if (shape < 1.5) c = mix(own, hole, cover(r - big * .5));
  else if (shape < 2.5) {
    // As sure as it is: a full knot, one with a hole, or a loop that is not closed.
    float turn_ = atan(spot.y, spot.x);
    if (sure < .75) c = mix(own, hole, cover(r - big * (sure < .4 ? .7 : .38)));
    else c *= 1. - .18 * smoothstep(3., 7., big) * (.5 + .5 * sin(r / big * 9. + turn_ * 2.));
    if (sure < .4) a *= smoothstep(-.1, .1, cos(turn_ + .8) + .72);
  } else if (sure > .5) c = mix(own, hole, cover(abs(r - big * .66) - big * .09));
  else c = mix(mix(own, hole, cover(r - big * .62)), own, cover(r - big * .28));
  a *= strength;
  colour = vec4(c * a, a);
}`;

const GROUND_VERTEX = `
${EYE}
uniform vec4 strip; // from day, to day, near, far
void main() {
  vec3 p = see(vec3(mix(strip.x, strip.y, float(gl_VertexID % 2)), 0., mix(strip.z, strip.w, float(gl_VertexID / 2))));
  gl_Position = onPage(p.xy);
}`;
const GROUND_FRAGMENT = `
uniform vec4 cloth;
out vec4 colour;
void main() { colour = vec4(cloth.rgb * cloth.a, cloth.a); }`;

const KEPT_VERTEX = "void main() { gl_Position = vec4(vec2(gl_VertexID % 2, gl_VertexID / 2) * 4. - 1., 0., 1.); }";
const KEPT_FRAGMENT = "uniform sampler2D kept; out vec4 colour; void main() { colour = texelFetch(kept, ivec2(gl_FragCoord.xy), 0); }";

export type Look = {
  eye: Eye;
  /** The moment shown and the day it is now; at now itself what is still to come shows too. And the day from which all of it is woven. */
  moment: number; now: number; far: number;
  /** How much everything that is not lit still shows, and each shape of mark, from 0 to 1. */
  veil: number; only: readonly [number, number, number, number];
  /** How far the graph is still wound up in the ribbon it came from, where that lies, and the first day. */
  wound: number; pose: Pose; first: number;
  time: number; zoom: number;
};
export type Strip = { from: number; to: number; near: number; far: number; ink: Rgb; strength: number };
/** The numbers of some rows: `high` of their lines stand tall enough to throw a shadow and come first. */
export type Cloth = { lines: Float32Array; high: number; marks: Float32Array };
type Bolt = { lines: Instances; marks: Instances; high: number };

export function loom(canvas: HTMLCanvasElement, parts: number) {
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: false, depth: false, stencil: false, powerPreference: "high-performance" });
  if (!gl) return null;
  const common = ["eye", "turn", "frame", "moment", "zoom", "px", "fade", "off", "inks", "time", "wind", "span"];
  const line = program(gl, lineShader(parts), LINE_FRAGMENT, [...common, "pose", "lie", "shade"]);
  const mark = program(gl, MARK_VERTEX, MARK_FRAGMENT, [...common, "only"]);
  const ground = program(gl, GROUND_VERTEX, GROUND_FRAGMENT, [...common, "strip", "cloth"]);
  const again = program(gl, KEPT_VERTEX, KEPT_FRAGMENT, []);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
  const bare = gl.createVertexArray();
  // What does not move by itself is drawn once and kept, so at rest only what is open costs anything.
  const kept = gl.createTexture(), into = gl.createFramebuffer();
  let ratio = 1, width = 1, height = 1;
  const inks = new Float32Array((INK.person + MOST_PEOPLE) * 3);
  const none = new Float32Array(0);
  const bolt = ({ lines, marks, high }: Cloth): Bolt => ({ lines: instances(gl, lines, LINE), marks: instances(gl, marks, MARK), high });
  const lit = bolt({ lines: none, marks: none, high: 0 });
  /** What was brought to the chip stays there, for as long as the graph has it. */
  const brought = new Map<Cloth, Bolt>();
  let layers: Bolt[] = [], air = lit;

  const set = (brush: typeof line, { eye, moment, now, far, zoom, time, wound, first }: Look, fade: number, cut = true) => {
    gl.useProgram(brush.p);
    gl.uniform4f(brush.at.eye!, eye.t, eye.day, eye.high, eye.deep);
    gl.uniform4f(brush.at.turn!, Math.cos(eye.yaw), Math.sin(eye.yaw), Math.cos(eye.tilt), Math.sin(eye.tilt));
    gl.uniform4f(brush.at.frame!, eye.x, eye.y, width, height);
    gl.uniform2f(brush.at.wind!, wound, first);
    gl.uniform2f(brush.at.span!, now, cut ? far : -1e6);
    gl.uniform3fv(brush.at.inks!, inks);
    for (const [name, v] of [["moment", moment], ["zoom", zoom], ["px", ratio], ["fade", fade], ["off", eye.far], ["time", time]] as const) gl.uniform1f(brush.at[name]!, v);
  };
  const lines = (from: Instances, look: Look, fade: number, cut: boolean, shade = 0, count = from.count) => {
    if (!count) return;
    set(line, look, fade, cut);
    gl.uniform2fv(line.at.pose!, look.pose.line.flat());
    gl.uniform3fv(line.at.lie!, look.pose.wide);
    gl.uniform1f(line.at.shade!, shade);
    gl.bindVertexArray(from.vao);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, (parts + 1) * 2, count);
  };
  const marks = (from: Instances, look: Look, fade: number, cut: boolean, only: Look["only"] = [1, 1, 1, 1]) => {
    if (!from.count) return;
    set(mark, look, fade, cut);
    gl.uniform4fv(mark.at.only!, only);
    gl.bindVertexArray(from.vao);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, from.count);
  };
  const refill = (of: Instances, data: Float32Array, floats: number) => {
    gl.bindBuffer(gl.ARRAY_BUFFER, of.buffer);
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.DYNAMIC_DRAW);
    of.count = data.length / floats;
  };
  const clear = () => (gl.clearColor(0, 0, 0, 0), gl.clear(gl.COLOR_BUFFER_BIT));

  return {
    clear,
    ink(palette: Rgb[]) { inks.fill(0); inks.set(palette.flat().slice(0, inks.length)); },
    fit(w: number, h: number, by: number) {
      [width, height, ratio] = [w, h, by];
      canvas.width = Math.max(1, Math.round(w * by));
      canvas.height = Math.max(1, Math.round(h * by));
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.bindTexture(gl.TEXTURE_2D, kept);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, canvas.width, canvas.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.bindFramebuffer(gl.FRAMEBUFFER, into);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, kept, 0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    },
    /** Takes the layers of a graph and what is in the air; only what is new is sent to the chip. */
    load(of: Cloth[], over: Cloth) {
      const [now, was] = [new Set([...of, over]), brought];
      for (const c of now) if (!was.has(c)) was.set(c, bolt(c));
      for (const [c, { lines, marks }] of was) {
        if (now.has(c)) continue;
        for (const { vao, buffer } of [lines, marks]) (gl.deleteVertexArray(vao), gl.deleteBuffer(buffer));
        was.delete(c);
      }
      layers = of.map((c) => was.get(c)!);
      air = was.get(over)!;
    },
    /** `fresh` when anything but what is open or lit looks other than last time. */
    draw(look: Look, strips: Strip[], l: Float32Array, m: Float32Array, fresh: boolean, night: boolean) {
      if (fresh) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, into);
        clear();
        const settled = 1 - Math.min(1, look.wound * 1.4);
        set(ground, look, 1);
        gl.bindVertexArray(bare);
        for (const s of strips) {
          gl.uniform4f(ground.at.strip!, s.from, s.to, s.near, s.far);
          gl.uniform4f(ground.at.cloth!, ...s.ink, s.strength * settled);
          gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        }
        const shadow = night ? 0.3 : 0.075;
        // The first layer holds what goes on, which is there however old it is.
        layers.forEach((l, i) => lines(l.lines, look, look.veil, i > 0, shadow, l.high));
        lines(air.lines, look, look.veil, false, shadow);
        layers.forEach((l, i) => marks(l.marks, look, look.veil, i > 0, look.only));
        // A thin light line on dark looks thinner than a dark one on light.
        layers.forEach((l, i) => lines(l.lines, look, look.veil * (night ? 1.35 : 1), i > 0));
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      }
      clear();
      gl.useProgram(again.p);
      gl.bindTexture(gl.TEXTURE_2D, kept);
      gl.bindVertexArray(bare);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      lines(air.lines, look, look.veil, false);
      marks(air.marks, look, look.veil, false, look.only);
      refill(lit.lines, l, lineSize);
      refill(lit.marks, m, markSize);
      lines(lit.lines, look, 1, false);
      marks(lit.marks, look, 1, false);
      gl.bindVertexArray(null);
    },
  };
}
export type Loom = NonNullable<ReturnType<typeof loom>>;
