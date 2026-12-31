// Draws cloth, yarn and sewn words as the things they are: woven, twisted, lit from one side and
// throwing shadows. The film only says where they lie and how far they have got.
import { program, type Rgb } from "../../map/gl";
import { ROW, type Film, type Hers, type Placed, type Shot, type Yarn } from "./film";
import { clamp, mix, type P3 } from "./paths";

const LIGHT = `
uniform vec3 uEye, uSun, uSunC, uSky, uBounce, uBg, uHead;
uniform float uHeadI, uFog;
/** What the end of her thread gives to what lies around it. */
vec3 lamp(vec3 p, vec3 n) { vec3 g = uHead - p; float d = dot(g, g); return vec3(1., .40, .20) * uHeadI * max(0., dot(n, normalize(g)) * .7 + .3) / (.35 + d * 1.7); }
float air(float d) { return exp(-pow(max(0., d - 14.) * uFog, 1.6)); }`;
const FOLD = `float fold(vec2 p) { return .10 * sin(p.x * .42 + p.y * .21) + .07 * sin(p.x * .19 - p.y * .53 + 1.3) + .035 * sin(p.x * 1.05 + p.y * .8); }`;
const CHANCE = `
float h1(float n) { return fract(sin(n * 127.1) * 43758.5453); }
float h2(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float n2(vec2 p) { vec2 i = floor(p), f = fract(p); f = f * f * (3. - 2. * f); return mix(mix(h2(i), h2(i + vec2(1, 0)), f.x), mix(h2(i + vec2(0, 1)), h2(i + vec2(1, 1)), f.x), f.y); }`;
const SHADE = `
uniform sampler2D uShade; uniform vec4 uOver; // west, north, width and depth of what the shadows are kept for
float shade(vec2 p) { vec2 q = (p - uOver.xy) / uOver.zw; float s = textureLod(uShade, q, 1.2).r * .55 + textureLod(uShade, q, 2.6).r * .45 + textureLod(uShade, q, 4.2).r * .35; vec2 e = smoothstep(vec2(0.), vec2(.03), q) * smoothstep(vec2(0.), vec2(.03), 1. - q); return clamp(s, 0., 1.) * e.x * e.y; }`;

const CLOTH_VERTEX = `
layout(location=0) in vec2 a;
uniform mat4 uSee; uniform vec4 uCloth;
out vec3 P;
${FOLD}
void main() { vec2 p = mix(uCloth.xz, uCloth.yw, a); P = vec3(p.x, fold(p), p.y); gl_Position = uSee * vec4(P, 1.); }`;
const CLOTH_FRAGMENT = `
in vec3 P; out vec4 o;
uniform vec4 uCloth; uniform vec2 uHem; uniform float uMidnight, uDay;
${FOLD}${CHANCE}${LIGHT}${SHADE}
void main() {
  vec2 p = P.xz;
  float e = .02;
  vec3 N = normalize(vec3(fold(p - vec2(e, 0)) - fold(p + vec2(e, 0)), 2. * e, fold(p - vec2(0, e)) - fold(p + vec2(0, e))));
  // The weave: over one, under one; no two threads quite alike.
  const float F = 23.;
  vec2 q = p * F, c = floor(q), f = fract(q) - .5;
  float wide = max(fwidth(q.x), fwidth(q.y)), fine = 1. - smoothstep(.24, .62, wide);
  // What has not come yet is not woven: only the long threads run on, fewer and fewer of them.
  float gone = p.x - mix(.12, uHem.y, smoothstep(0., .35, p.y - uHem.x + n2(vec2(p.x * 2., 5.)) * .2)) - n2(vec2(c.y * .9, 3.)) * .5 - h1(c.y) * .3;
  float bare = smoothstep(0., .05, gone);
  float over = mix(mod(c.x + c.y, 2.), 0., bare);
  vec2 across = over > .5 ? vec2(f.x, 0.) : vec2(0., f.y);
  float along = over > .5 ? f.y : f.x, dome = cos((over > .5 ? f.x : f.y) * 3.1416) * mix(.72 + .28 * cos(along * 3.1416), 1., bare);
  N = normalize(N + vec3(across.x, 0., across.y) * 1.15 * fine);
  float slub = (n2(vec2(c.x * 1.7, p.y * .55)) + n2(vec2(p.x * .55, c.y * 1.7 + 40.))) * .5, broad = (n2(vec2(p.x * 7., p.y * .3)) + n2(vec2(p.x * .3, p.y * 7. + 9.))) * .5;
  vec3 base = vec3(.835, .795, .715) * (.86 + .17 * slub * mix(.5, 1., fine) + .11 * broad);
  base *= mix(1., .62 + .45 * dome, fine * .85);
  // Each midnight is a line in it.
  float day = (p.x - uMidnight) / uDay, line = 1. - smoothstep(.006, .016, abs(fract(day + .5) - .5));
  base = mix(base, base * vec3(.66, .73, .88), line * .8);
  vec3 L = uSun, V = normalize(uEye - P);
  float s = shade(p), lit = max(0., dot(N, L) * .86 + .14), sheen = pow(1. - max(0., dot(N, V)), 3.) * .28;
  vec3 col = base * (uSunC * lit * (1. - .62 * s) + uSky * (.55 + .45 * N.y) * (1. - .36 * s) + uBounce * (1. - N.y) * .6) + uSunC * sheen * .12 * base;
  col += base * lamp(P, N);
  // Between the long threads there is nothing under them.
  float thread = 1. - smoothstep(.16, .30, abs(f.y + .1 * sin(p.x * 1.3 + c.y * 2.1)));
  float keeps = step(h1(c.y + 7.), mix(.8, .1, smoothstep(0., 13., gone)));
  float shows = mix(1., mix(.18, thread, fine) * keeps, bare);
  float d = length(uEye - P);
  float rim = smoothstep(0., 3., min(min(p.x - uCloth.x, uCloth.y - p.x), min(p.y - uCloth.z, uCloth.w - p.y)));
  o = vec4(mix(uBg, col, shows * rim * air(d)), d / 100.);
}`;

const SWAY = `
uniform float uGrown, uTime, uFat;
/** The end that is in the air is never still. */
vec3 held(vec3 a, float loose) { float u = loose, b = u * u; return a + vec3(b * .10 * sin(uTime * .9 + u * 2.4 + a.z * 3.), b * u * .55, b * .12 * sin(uTime * .73 + 1. + u * 2. + a.z * 5.)); }
float thick(float along, float r) { float left = uGrown - along; return left <= 0. ? 0. : r * uFat * (1. - .7 * pow(clamp(1. - left / .45, 0., 1.), 2.)); }`;
const YARN_VERTEX = `
layout(location=0) in vec3 a;
layout(location=1) in vec3 t;
layout(location=2) in vec3 how; // side, how far along, how thick
layout(location=3) in vec4 ink; // and how loose
uniform mat4 uSee; uniform vec3 uEye;
${SWAY}
out vec3 P, S, C; out vec2 U;
void main() {
  vec3 p = held(a, ink.w), s = normalize(cross(t, uEye - p));
  P = p + s * how.x * thick(how.y, how.z); S = s; C = ink.rgb; U = vec2(how.x, how.y * .075 / max(how.z, .01));
  gl_Position = uSee * vec4(P, 1.);
}`;
const YARN_FRAGMENT = `
in vec3 P, S, C; in vec2 U; out vec4 o;
uniform vec3 uHot; uniform float uGlow, uNight;
${LIGHT}
void main() {
  float v = clamp(U.x, -1., 1.), c = sqrt(max(0., 1. - v * v));
  vec3 V = normalize(uEye - P), X = normalize(S), T = normalize(cross(V, X));
  // Two plies twisted round each other, each of many hairs.
  float a = U.y * 17. + asin(v) * 1.55, ply = abs(fract(a / 3.1416) - .5) * 2., fine = 1. - smoothstep(.35, 1., fwidth(U.y * 17. / 3.1416));
  float hair = sin(U.y * 118. + asin(v) * 7.) * .5 + .5, soft = 1. - smoothstep(.3, 1., fwidth(U.y * 118.) / 3.1416);
  vec3 N = normalize(X * v + V * c + T * (ply - .5) * .75 * fine);
  float groove = mix(1., smoothstep(0., .42, ply) * .62 + .42, fine);
  float lit = max(0., dot(N, uSun) * .78 + .22), spec = pow(max(0., dot(N, normalize(uSun + V))), 26.) * .22, rim = pow(1. - c, 2.) * .35;
  vec3 b = C * (1. + uNight) * groove * (1. - .16 * hair * soft);
  vec3 col = b * (uSunC * lit + uSky * (.6 + .4 * N.y) * 1.05 + uBounce * .5) + uSunC * spec * groove * .5 + b * uSky * rim;
  col += b * lamp(P, N) * .8 * (1. - uGlow) + uHot * uGlow * (.62 + .45 * c) * groove;
  // At night everybody still has their own colour.
  col += C * uNight * (.10 + .10 * c) * groove * (1. - uGlow);
  float d = length(uEye - P);
  o = vec4(mix(uBg, col, air(d)), d / 100.);
}`;
const SHADE_VERTEX = `
layout(location=0) in vec3 a;
layout(location=1) in vec3 t;
layout(location=2) in vec3 how;
layout(location=3) in vec4 ink;
uniform vec4 uOver; uniform vec2 uLean;
${SWAY}
void main() {
  vec3 p = held(a, ink.w); vec2 s = normalize(vec2(-t.z, t.x) + 1e-5) * how.x * thick(how.y, how.z);
  vec2 q = (p.xz + s - uLean * max(0., p.y) - uOver.xy) / uOver.zw;
  gl_Position = vec4(q * 2. - 1., 0., 1.);
}`;

const SEWN_VERTEX = `
layout(location=0) in vec2 a;
uniform mat4 uSee; uniform vec4 uAt; // west, north, width, depth
out vec3 P; out vec2 U;
${FOLD}
void main() { vec2 p = uAt.xy + a * uAt.zw; P = vec3(p.x, fold(p) + .022, p.y); U = a; gl_Position = uSee * vec4(P, 1.); }`;
/** Letters filled with stitches that lie side by side at one slant; each begins and ends where it happened to. */
const SEWN_FRAGMENT = `
in vec3 P; in vec2 U; out vec4 o;
uniform sampler2D uWords; uniform vec4 uAt; uniform float uRows, uGlow; uniform vec2 uFront; uniform vec3 uInk, uHot;
${CHANCE}${LIGHT}${SHADE}
float letter(vec2 u, float lod) { return textureLod(uWords, u, lod).r; }
float dome(vec2 u) { vec2 e = vec2(3.) / vec2(textureSize(uWords, 0)); return (letter(u + e, 2.4) + letter(u - e, 2.4) + letter(u + vec2(e.x, -e.y), 2.4) + letter(u + vec2(-e.x, e.y), 2.4)) * .25; }
void main() {
  vec2 p = U * uAt.zw;
  float row = min(uRows - 1., floor(U.y * uRows)), ahead = row < uFront.y ? 99. : row > uFront.y ? -99. : uFront.x - p.x;
  const vec2 way = vec2(.5, -.866), side = vec2(.866, .5);
  float q = dot(p, side) * 44., id = floor(q), f = fract(q) - .5, fine = 1. - smoothstep(.45, 1.1, fwidth(q));
  float slip = (h1(id + row * 91.) - .5) * .02;
  vec2 u = U + way * slip / uAt.zw * fine;
  float sharp = textureLod(uWords, u, max(0., log2(fwidth(U.x) * float(textureSize(uWords, 0).x)))).r;
  float a = smoothstep(.32, .62, sharp) * smoothstep(0., .03, ahead);
  if (a < .004) discard;
  vec2 e = vec2(.022) / uAt.zw;
  vec3 N = normalize(vec3(dome(U - vec2(e.x, 0)) - dome(U + vec2(e.x, 0)), .62, dome(U - vec2(0, e.y)) - dome(U + vec2(0, e.y))));
  N = normalize(N + vec3(side.x, 0., side.y) * f * .95 * fine);
  float round_ = mix(1., .58 + .5 * cos(f * 3.1416), fine), sheen = pow(max(0., 1. - abs(dot(normalize(uSun + normalize(uEye - P)), vec3(way.x, 0., way.y)))), 5.);
  vec3 b = uInk * round_ * (.9 + .2 * h1(id * 1.7 + row));
  float s = shade(P.xz);
  vec3 col = b * (uSunC * (max(0., dot(N, uSun)) * .9 + .1) * (1. - .6 * s) + uSky * 1.05 + uBounce * .5) + uSunC * sheen * .05 * round_;
  // Fresh from the needle it still glows.
  float hot = uGlow * (.62 + .9 * exp(-max(0., ahead) * 1.1) * step(ahead, 50.));
  col += b * lamp(P, N) * .5 + uHot * hot * round_ * (.8 + .3 * dome(U));
  float d = length(uEye - P);
  o = vec4(mix(uBg, col, air(d)), a);
}`;

const POST_VERTEX = "out vec2 u; void main() { u = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2); gl_Position = vec4(u * 2. - 1., 0., 1.); }";
const post = (dots: number) => `
in vec2 u; out vec4 o;
uniform sampler2D uPicture; uniform vec2 uPx; uniform float uSharp, uBlur, uTime, uGlowFrom, uTint;
float off(float d) { return clamp(abs(d - uSharp) / max(d, .5) * uBlur, 0., 1.); }
void main() {
  vec4 m = textureLod(uPicture, u, 0.);
  float d = m.a * 100., r = off(d), w = 1., asp = uPx.x / uPx.y, turn = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453) * 6.283;
  vec3 s = m.rgb;
  for (int i = 1; i < ${dots}; i++) {
    float k = sqrt(float(i) / ${dots}.), a = float(i) * 2.39996 + turn * .35;
    vec4 c = textureLod(uPicture, u + vec2(cos(a) * asp, sin(a)) * k * uPx.y * 22., 0.);
    float dc = c.a * 100., rc = off(dc), g = smoothstep(k - .12, k + .12, dc > d ? min(rc, r) : rc);
    s += c.rgb * g; w += g;
  }
  vec3 c = s / w, glow = vec3(0.);
  for (int i = 0; i < 16; i++) {
    float a = float(i) * 2.39996 + turn, k = sqrt((float(i) + .5) / 16.);
    vec3 b = textureLod(uPicture, u + vec2(cos(a) * asp, sin(a)) * k * uPx.y * 46., 0.).rgb;
    float y = dot(b, vec3(.4, .5, .1));
    glow += b * max(0., y - uGlowFrom) / max(y, .01);
  }
  c = (c + glow / 16. * .9) * uTint;
  c = (c * (2.51 * c + .03)) / (c * (2.43 * c + .59) + .14);
  float l = dot(c, vec3(.3, .59, .11));
  c = mix(vec3(l), c, 1.06);
  vec2 q = (u - .5) * vec2(1., .92);
  c *= 1. - dot(q, q) * .6;
  c = pow(clamp(c, 0., 1.), vec3(1. / 2.2)) + (fract(sin(dot(gl_FragCoord.xy + uTime * 61., vec2(12.9898, 78.233))) * 43758.5453) - .5) * .012;
  o = vec4(c, 1.);
}`;

/** The light by day, with the sun low, and at night: where it comes from, its colour, the sky's, what the ground gives back, what lies beyond, how thick the air is, how open the eye. */
const HOURS = [
  [-0.5, 0.7, 0.34, 1.3, 1.08, 0.8, 0.2, 0.225, 0.285, 0.08, 0.06, 0.05, 0.8, 0.7, 0.56, 0.006, 1],
  [-0.84, 0.36, -0.2, 2.0, 0.98, 0.48, 0.12, 0.15, 0.29, 0.14, 0.07, 0.04, 0.3, 0.165, 0.14, 0.014, 0.9],
  [0.5, 0.62, -0.55, 0.075, 0.115, 0.25, 0.016, 0.023, 0.062, 0.006, 0.006, 0.016, 0.0045, 0.007, 0.02, 0.022, 0.82],
];
const linear = (c: Rgb): Rgb => c.map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)) as Rgb;
/** Wool takes a colour deeper than a page shows it. */
const wool = (c: Rgb): Rgb => { const l = linear(c), m = (l[0] + l[1] + l[2]) / 3; return l.map((v) => clamp((m + (v - m) * 1.5) * 0.82, 0.012)) as Rgb; };

const norm = (a: P3): P3 => { const l = Math.hypot(...a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
const cross = (a: P3, b: P3): P3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a: P3, b: P3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
/** Across the page the eye takes in so much. */
export const FIELD = 34;
/** From a place on the cloth to the page. */
export function seen(eye: P3, look: P3, asp: number): Float32Array {
  const z = norm([eye[0] - look[0], eye[1] - look[1], eye[2] - look[2]]), x = norm(cross([0, 1, 0], z)), y = cross(z, x), f = 1 / Math.tan((FIELD * Math.PI) / 360), n = 0.2, r = 160, a = (r + n) / (n - r), b = (2 * r * n) / (n - r), fx = f / asp;
  return new Float32Array([fx * x[0], f * y[0], a * z[0], -z[0], fx * x[1], f * y[1], a * z[1], -z[1], fx * x[2], f * y[2], a * z[2], -z[2], -fx * dot(x, eye), -f * dot(y, eye), -a * dot(z, eye) + b, dot(z, eye)]);
}
/** Where a place is on the page, from 0 to 1 each way, and how far in front of the eye. */
export function onPage(m: Float32Array, [x, y, z]: P3): P3 {
  const w = m[3]! * x + m[7]! * y + m[11]! * z + m[15]!;
  return [((m[0]! * x + m[4]! * y + m[8]! * z + m[12]!) / w) * 0.5 + 0.5, 0.5 - ((m[1]! * x + m[5]! * y + m[9]! * z + m[13]!) / w) * 0.5, w];
}

/** What each is by day, and what her own thread, what is to come and somebody's words are like while they glow. */
export type Inks = { person: (id: string) => Rgb; petal: Rgb; copper: Rgb; indigo: Rgb; warm: Rgb; bright: Rgb; cool: Rgb; lamp: (id: string) => Rgb };
const FLOATS = 13, SHADES = [3072, 1024] as const, REACH = [56, 19] as const;

export function yarnOn(canvas: HTMLCanvasElement) {
  const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, powerPreference: "high-performance" });
  if (!gl || !(gl.getExtension("EXT_color_buffer_float") ?? gl.getExtension("EXT_color_buffer_half_float"))) return null;
  const lights = ["uEye", "uSun", "uSunC", "uSky", "uBounce", "uBg", "uHead", "uHeadI", "uFog", "uSee"], shades = ["uShade", "uOver"], sway = ["uGrown", "uTime", "uFat"];
  const cloth = program(gl, CLOTH_VERTEX, CLOTH_FRAGMENT, [...lights, ...shades, "uCloth", "uHem", "uMidnight", "uDay"]);
  const yarn = program(gl, YARN_VERTEX, YARN_FRAGMENT, [...lights, ...sway, "uHot", "uGlow", "uNight"]);
  const shadow = program(gl, SHADE_VERTEX, "out vec4 o; void main() { o = vec4(1.); }", [...sway, "uOver", "uLean"]);
  const sewn = program(gl, SEWN_VERTEX, SEWN_FRAGMENT, [...lights, ...shades, "uWords", "uAt", "uRows", "uFront", "uGlow", "uInk", "uHot"]);
  const [clear, quick] = [44, 20].map((dots) => program(gl, POST_VERTEX, post(dots), ["uPicture", "uPx", "uSharp", "uBlur", "uTime", "uGlowFrom", "uTint"])) as [ReturnType<typeof program>, ReturnType<typeof program>];

  const texture = (small: number = gl.LINEAR) => {
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    for (const [k, v] of [[gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_MIN_FILTER, small]] as const) gl.texParameteri(gl.TEXTURE_2D, k, v);
    return t;
  };
  const target = (t: WebGLTexture) => { const f = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, f); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0); return f; };
  /** A sheet of so many squares, from 0 to 1 each way. */
  const sheet = (across: number, down: number) => {
    const at = new Float32Array((across + 1) * (down + 1) * 2), of = new Uint32Array(across * down * 6);
    for (let j = 0, k = 0; j <= down; j++) for (let i = 0; i <= across; i++) (at[k++] = i / across, at[k++] = j / down);
    for (let j = 0, k = 0; j < down; j++) for (let i = 0; i < across; i++) { const a = j * (across + 1) + i, b = a + across + 1; for (const n of [a, b, a + 1, a + 1, b, b + 1]) of[k++] = n; }
    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, at, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, of, gl.STATIC_DRAW);
    gl.bindVertexArray(null);
    return { vao, count: of.length };
  };
  const ground = sheet(560, 90), patch = sheet(60, 8), bare = gl.createVertexArray();
  const shade = texture(gl.LINEAR_MIPMAP_LINEAR);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, ...SHADES, 0, gl.RED, gl.UNSIGNED_BYTE, null);
  gl.generateMipmap(gl.TEXTURE_2D);
  const shaded = target(shade), drawn = gl.createFramebuffer(), depth = gl.createRenderbuffer(), colour = gl.createRenderbuffer();
  let picture = texture(), pictured = target(picture), width = 1, height = 1;

  /** Every thread goes to the chip once; how much of it is there is one number later. */
  type Piece = { first: number; count: number };
  let film: Film | null = null, inks: Inks | null = null, all: WebGLVertexArrayObject | null = null, held: Piece[] = [], still: Piece = { first: 0, count: 0 }, pictures: WebGLTexture[] = [];
  const buffers = [gl.createBuffer(), gl.createBuffer()] as const;
  const lay = (threads: { points: P3[]; radius: number; ink: Rgb; loose?: number; under?: boolean[] }[]): Piece[] => {
    const many = threads.reduce((n, t) => n + t.points.length, 0), data = new Float32Array(many * 2 * FLOATS), of = new Uint32Array(threads.reduce((n, t) => n + (t.points.length - 1) * 6, 0));
    let v = 0, i = 0;
    const pieces = threads.map(({ points, radius, ink, loose, under }) => {
      const first = i;
      let along = 0;
      points.forEach((p, k) => {
        const a = points[Math.max(0, k - 1)]!, b = points[Math.min(points.length - 1, k + 1)]!, way = norm([b[0] - a[0], b[1] - a[1], b[2] - a[2]]);
        if (k) along += Math.hypot(p[0] - a[0], p[1] - a[1], p[2] - a[2]);
        const free = loose ? loose * clamp(1 - (points.length - 1 - k) / 26) : 0;
        for (const side of [-1, 1]) { data.set([...p, ...way, side, along, under?.[k] ? 0 : radius, ...ink, free], v * FLOATS); v++; }
        if (k) for (const n of [v - 4, v - 3, v - 2, v - 2, v - 3, v - 1]) of[i++] = n;
      });
      return { first, count: i - first };
    });
    all ??= gl.createVertexArray();
    gl.bindVertexArray(all);
    gl.bindBuffer(gl.ARRAY_BUFFER, buffers[0]);
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    let from = 0;
    [3, 3, 3, 4].forEach((size, n) => { gl.enableVertexAttribArray(n); gl.vertexAttribPointer(n, size, gl.FLOAT, false, FLOATS * 4, from * 4); from += size; });
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, buffers[1]);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, of, gl.STATIC_DRAW);
    gl.bindVertexArray(null);
    return pieces;
  };

  return {
    /** Once it is off the page the surface goes back at once with all that is on the chip: a browser has only a few, and takes the oldest away, which is the graph's own. */
    close() { if (!canvas.isConnected) gl.getExtension("WEBGL_lose_context")?.loseContext(); },
    hold(next: Film, colours: Inks) {
      film = next;
      inks = { ...colours, petal: linear(colours.petal), copper: wool(colours.copper), indigo: wool(colours.indigo), warm: linear(colours.warm), bright: linear(colours.bright), cool: linear(colours.cool), lamp: (id) => linear(colours.lamp(id)) };
      const of = (y: Yarn) => ({ ...y, ink: wool(colours.person(y.ink)) }), her = (h: Hers) => ({ ...h.way, radius: h.radius, ink: inks![h.ink] });
      const pieces = lay([...next.yarn.map(of), ...next.lit.map(of), ...next.hers.map(her)]);
      still = { first: 0, count: pieces.slice(0, next.yarn.length).reduce((n, p) => n + p.count, 0) };
      held = pieces.slice(next.yarn.length);
      pictures.forEach((t) => gl.deleteTexture(t));
      pictures = next.words.map(({ picture: from }: Placed) => {
        const t = texture(gl.LINEAR_MIPMAP_LINEAR);
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, gl.RED, gl.UNSIGNED_BYTE, from);
        gl.generateMipmap(gl.TEXTURE_2D);
        return t;
      });
    },
    fit(w: number, h: number) {
      if (w === width && h === height) return;
      [width, height] = [canvas.width = w, canvas.height = h];
      const dots = Math.min(4, gl.getParameter(gl.MAX_SAMPLES) as number);
      gl.bindFramebuffer(gl.FRAMEBUFFER, drawn);
      for (const [b, as, at] of [[colour, gl.RGBA16F, gl.COLOR_ATTACHMENT0], [depth, gl.DEPTH_COMPONENT24, gl.DEPTH_ATTACHMENT]] as const) {
        gl.bindRenderbuffer(gl.RENDERBUFFER, b);
        gl.renderbufferStorageMultisample(gl.RENDERBUFFER, dots, as, w, h);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, at, gl.RENDERBUFFER, b);
      }
      gl.deleteTexture(picture);
      gl.deleteFramebuffer(pictured);
      picture = texture();
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
      pictured = target(picture);
    },
    draw(shot: Shot, see: Float32Array, time: number, plain: boolean) {
      if (!film || !inks) return;
      const u = clamp(shot.night) * 2, [a, b] = u < 1 ? [HOURS[0]!, HOURS[1]!] : [HOURS[1]!, HOURS[2]!], l = a.map((v, i) => mix(v, b[i]!, u < 1 ? u : u - 1));
      const sun = norm([l[0]!, l[1]!, l[2]!]), night = clamp(u - 1), off = Math.hypot(shot.eye[0] - shot.look[0], shot.eye[1] - shot.look[1], shot.eye[2] - shot.look[2]);
      // From far away yarn as thin as it is would be a hair.
      const fat = 1 + clamp((off - 12) / 18) * 0.7, over = [shot.look[0] - REACH[0] / 2, shot.look[2] - REACH[1] * 0.62, ...REACH] as const;
      const thick = (i: number) => (i < film!.lit.length ? 1 : shot.hers[i - film!.lit.length]!.thick);
      const moves = (p: ReturnType<typeof program>, grown: number, i: number) => (gl.uniform1f(p.at.uGrown!, grown), gl.uniform1f(p.at.uTime!, time), gl.uniform1f(p.at.uFat!, fat * thick(i)));
      const threads = (draw: (piece: Piece, i: number) => void) => (draw(still, -1), held.forEach(draw));
      const grown = (i: number) => (i < 0 ? 1e6 : i < film!.lit.length ? (shot.lit[i]! > 0.01 ? 1e6 : 0) : shot.hers[i - film!.lit.length]!.grown);
      const strip = ({ first, count }: Piece) => gl.drawElements(gl.TRIANGLES, count, gl.UNSIGNED_INT, first * 4);

      gl.disable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
      gl.bindFramebuffer(gl.FRAMEBUFFER, shaded);
      gl.viewport(0, 0, ...SHADES);
      gl.clearColor(0, 0, 0, 1);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.useProgram(shadow.p);
      const long = Math.min(1.6, 1 / sun[1]) * 0.55;
      gl.uniform4f(shadow.at.uOver!, ...over);
      gl.uniform2f(shadow.at.uLean!, sun[0] * long, sun[2] * long);
      gl.bindVertexArray(all);
      threads((piece, i) => { const g = grown(i); if (g > 0) (moves(shadow, g, i), strip(piece)); });
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, shade);
      gl.generateMipmap(gl.TEXTURE_2D);

      gl.bindFramebuffer(gl.FRAMEBUFFER, drawn);
      gl.viewport(0, 0, width, height);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.clearColor(l[12]!, l[13]!, l[14]!, 0.9);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      const lit = (p: ReturnType<typeof program>) => {
        gl.useProgram(p.p);
        gl.uniformMatrix4fv(p.at.uSee!, false, see);
        for (const [name, v] of [["uEye", shot.eye], ["uSun", sun], ["uSunC", l.slice(3, 6)], ["uSky", l.slice(6, 9)], ["uBounce", l.slice(9, 12)], ["uBg", l.slice(12, 15)], ["uHead", [shot.needle[0], shot.needle[1] + 0.12, shot.needle[2]]]] as const) gl.uniform3fv(p.at[name]!, v);
        gl.uniform1f(p.at.uHeadI!, shot.light * 0.6);
        gl.uniform1f(p.at.uFog!, l[15]!);
        if (p.at.uOver) (gl.uniform4f(p.at.uOver, ...over), gl.uniform1i(p.at.uShade!, 0));
      };
      lit(cloth);
      const { x0, x1, z0, z1, midnight, hem } = film.cloth;
      gl.uniform2f(cloth.at.uHem!, ...hem);
      gl.uniform4f(cloth.at.uCloth!, x0, x1, z0, z1);
      gl.uniform1f(cloth.at.uMidnight!, midnight);
      gl.uniform1f(cloth.at.uDay!, film.cloth.day);
      gl.bindVertexArray(ground.vao);
      gl.drawElements(gl.TRIANGLES, ground.count, gl.UNSIGNED_INT, 0);

      // The words lie in the cloth: they take its place, and how far it is stays as it was.
      lit(sewn);
      gl.enable(gl.BLEND);
      gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ZERO, gl.ONE);
      gl.uniform1i(sewn.at.uWords!, 1);
      gl.uniform3fv(sewn.at.uInk!, inks.indigo);
      gl.uniform3fv(sewn.at.uHot!, inks.warm);
      gl.activeTexture(gl.TEXTURE1);
      gl.bindVertexArray(patch.vao);
      film.words.forEach((w, i) => {
        const { front, glow } = shot.sewn[i]!;
        if (front <= 0) return;
        let left = front, row = 0;
        while (row < w.rows.length && left >= w.rows[row]!) left -= w.rows[row++]!;
        gl.bindTexture(gl.TEXTURE_2D, pictures[i]!);
        gl.uniform4f(sewn.at.uAt!, w.x, w.z, w.wide, w.rows.length * ROW);
        gl.uniform1f(sewn.at.uRows!, w.rows.length);
        gl.uniform2f(sewn.at.uFront!, left, row);
        gl.uniform1f(sewn.at.uGlow!, glow);
        gl.drawElements(gl.TRIANGLES, patch.count, gl.UNSIGNED_INT, 0);
      });
      gl.disable(gl.BLEND);

      lit(yarn);
      gl.bindVertexArray(all);
      threads((piece, i) => {
        const g = grown(i);
        if (g <= 0) return;
        moves(yarn, g, i);
        gl.uniform3fv(yarn.at.uHot!, i < film!.lit.length ? inks!.lamp(film!.lit[Math.max(0, i)]!.ink) : inks![({ petal: "warm", copper: "bright", indigo: "cool" } as const)[film!.hers[i - film!.lit.length]!.ink]]);
        gl.uniform1f(yarn.at.uNight!, night);
        gl.uniform1f(yarn.at.uGlow!, i < 0 ? 0 : i < film!.lit.length ? shot.lit[i]! * night : shot.hers[i - film!.lit.length]!.glow);
        strip(piece);
      });

      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, drawn);
      gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, pictured);
      gl.blitFramebuffer(0, 0, width, height, 0, 0, width, height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.disable(gl.DEPTH_TEST);
      const last = plain ? quick : clear;
      gl.useProgram(last.p);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, picture);
      gl.uniform1i(last.at.uPicture!, 0);
      gl.uniform2f(last.at.uPx!, height / 720 / width, 1 / 720);
      for (const [name, v] of [["uSharp", off], ["uBlur", shot.blur * 1.5], ["uTime", time % 7], ["uGlowFrom", mix(2.2, 0.2, night)], ["uTint", l[16]!]] as const) gl.uniform1f(last.at[name]!, v);
      gl.bindVertexArray(bare);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    },
  };
}
export type Drawing = NonNullable<ReturnType<typeof yarnOn>>;
