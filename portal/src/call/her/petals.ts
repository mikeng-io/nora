// Petals and Mind: her flower as a living body of light, the net of thoughts round it, and the words she looks through in it.
import type { Body } from "./body";
import type { Kit, Sets } from "./kit";
import type { Word, Words } from "./words";

const PETAL = "M50.48 6.70C48.12 6.70 45.78 7.43 43.76 8.65C37.14 12.64 34.84 20.81 35.29 28.12C35.40 29.84 35.64 31.55 36.01 33.23C36.15 33.89 36.66 35.49 36.67 36.03C36.68 36.47 36.48 36.91 36.13 37.19C35.69 37.55 35.06 37.62 34.55 37.36C34.05 37.10 33.08 36.21 32.56 35.82C31.28 34.87 29.93 33.99 28.52 33.23C23.19 30.34 16.54 29.06 10.93 31.95C9.23 32.83 7.68 34.07 6.57 35.64C4.74 38.23 4.66 41.67 5.54 44.63C8.05 53.09 17.24 56.98 25.29 57.94C26.31 58.06 27.57 58.10 27.59 59.48C27.60 59.92 27.39 60.35 27.05 60.63C26.58 61.01 25.68 61.31 25.11 61.59C24.15 62.07 23.20 62.59 22.28 63.16C16.53 66.70 11.44 72.74 12.07 79.90C12.38 83.37 14.07 85.78 17.22 87.28C19.15 88.19 21.30 88.54 23.41 88.45C30.39 88.16 36.47 83.48 40.50 78.08C42.30 75.68 43.78 73.04 44.95 70.28C45.33 69.40 45.68 68.50 45.99 67.59C46.15 67.15 46.25 66.65 46.46 66.23C46.53 66.09 46.62 65.95 46.73 65.84C47.25 65.30 48.22 65.24 48.83 65.67C49.10 65.85 49.29 66.12 49.39 66.43C49.61 67.10 49.67 67.86 49.82 68.54C50.11 69.91 50.44 71.28 50.82 72.62C52.98 80.31 57.10 88.82 64.88 92.12C67.55 93.25 70.61 93.69 73.44 92.92C79.53 91.28 81.01 84.00 79.75 78.61C78.21 71.97 73.24 66.58 67.76 62.81C67.15 62.38 64.16 60.61 63.93 60.35C63.59 59.94 63.50 59.37 63.69 58.88C63.85 58.47 64.20 58.14 64.62 58.01C65.10 57.87 68.16 58.11 68.93 58.13C70.01 58.15 71.09 58.14 72.17 58.10C80.33 57.77 89.64 55.10 93.64 47.28C94.61 45.37 95.28 43.06 94.91 40.91C94.56 38.90 93.38 37.06 91.94 35.66C86.47 30.35 77.67 30.72 70.99 33.17C69.15 33.84 67.37 34.69 65.67 35.66C65.08 36.01 63.36 37.20 62.91 37.35C62.49 37.49 62.02 37.43 61.64 37.19C61.20 36.90 60.95 36.37 60.99 35.85C61.04 35.35 61.88 33.45 62.10 32.81C63.14 29.79 63.82 26.61 63.80 23.40C63.77 17.64 61.25 11.82 56.33 8.59C54.57 7.44 52.60 6.70 50.48 6.70Z";
const STAMENS = "M49.46 21.35C49.90 21.33 50.33 21.55 50.59 21.92C50.84 22.29 50.89 22.77 50.71 23.18C50.52 23.63 48.75 25.33 48.28 25.82C47.60 26.55 46.90 27.27 46.31 28.08C44.91 30.02 44.19 32.44 43.90 34.79C43.59 37.34 43.86 39.95 44.83 42.34C45.09 42.99 46.43 45.90 46.82 46.30C46.99 46.47 47.23 46.56 47.47 46.53C47.77 46.50 47.99 46.31 48.11 46.05C48.28 45.67 48.32 45.17 48.42 44.76C48.62 43.95 48.85 43.14 49.11 42.34C49.91 39.89 51.02 37.60 52.23 35.33C52.81 34.24 53.40 33.14 54.14 32.15C54.72 31.38 55.40 30.69 56.15 30.09C56.76 29.61 57.46 28.98 58.28 29.35C58.92 29.65 59.22 30.42 58.94 31.07C58.73 31.55 57.52 32.83 57.11 33.29C56.27 34.25 55.35 35.15 54.57 36.17C52.87 38.37 51.84 41.10 51.10 43.76C50.95 44.30 50.40 46.11 50.51 46.57C50.61 47.02 51.10 47.28 51.53 47.13C51.72 47.06 53.39 45.80 53.79 45.55C55.23 44.67 56.77 43.98 58.37 43.46C60.43 42.78 62.56 42.43 64.69 42.04C66.02 41.79 67.36 41.49 68.71 41.37C69.63 41.29 70.55 41.31 71.47 41.37C71.78 41.39 72.12 41.38 72.42 41.48C72.84 41.63 73.16 42.00 73.26 42.43C73.40 43.03 73.08 43.66 72.52 43.92C72.20 44.06 71.81 44.08 71.47 44.13C70.44 44.28 69.40 44.37 68.36 44.37C67.12 44.38 65.88 44.31 64.64 44.41C62.89 44.55 61.15 44.94 59.48 45.48C56.25 46.53 53.08 48.37 51.11 51.22C50.55 52.04 50.09 52.95 49.79 53.90C49.64 54.37 49.62 54.97 49.35 55.39C49.11 55.77 48.68 55.99 48.23 55.97C47.79 55.95 47.38 55.69 47.17 55.30C46.96 54.90 46.96 53.51 46.85 52.93C46.70 52.14 46.46 51.38 46.16 50.63C45.19 48.13 43.70 45.87 42.71 43.38C40.71 38.34 41.40 33.08 43.55 28.23C44.05 27.10 44.58 25.96 45.25 24.92C46.05 23.66 47.11 22.62 48.37 21.81C48.71 21.60 49.04 21.36 49.46 21.35Z";

/** Numbers from 0 to 1 that look like chance and are the same each time, so that she is. */
let seed = 0;
const luck = () => { seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
const bell = () => (luck() + luck() + luck() + luck() - 2) * 0.86;

const FLOWER = 90_000;
/** Points inside the emblem, from its own path: across, up, and how far from the edge. The first few are as even as all of them. */
function flower({ shape }: Kit) {
  const S = 420, c = document.createElement("canvas");
  c.width = c.height = S;
  const pen = c.getContext("2d", { willReadFrequently: true })!;
  pen.scale(S / 100, S / 100);
  pen.fill(new Path2D(PETAL + STAMENS), "evenodd");
  const ink = pen.getImageData(0, 0, S, S).data, far = new Float32Array(S * S), INF = 1e6;
  for (let i = 0; i < S * S; i++) far[i] = ink[i * 4 + 3]! > 127 ? INF : 0;
  const near = (i: number, j: number, d: number) => { if (far[j]! + d < far[i]!) far[i] = far[j]! + d; };
  for (let y = 1; y < S - 1; y++) for (let x = 1; x < S - 1; x++) { const i = y * S + x; near(i, i - 1, 1); near(i, i - S, 1); near(i, i - S - 1, 1.414); near(i, i - S + 1, 1.414); }
  for (let y = S - 2; y > 0; y--) for (let x = S - 2; x > 0; x--) { const i = y * S + x; near(i, i + 1, 1); near(i, i + S, 1); near(i, i + S + 1, 1.414); near(i, i + S - 1, 1.414); }
  const all: number[] = [], rim: number[] = [];
  for (let i = 0; i < S * S; i++) if (far[i]! > 0) { all.push(i); if (far[i]! < 2.2) rim.push(i); }
  const out = new Float32Array(FLOWER * 3);
  for (let k = 0; k < FLOWER; k++) {
    const from = k % 5 ? all : rim, i = from[Math.floor(luck() * from.length)]!;
    out[k * 3] = (((i % S) + luck()) / S * 100 - 49) / 45;
    out[k * 3 + 1] = (52 - (Math.floor(i / S) + luck()) / S * 100) / 45;
    out[k * 3 + 2] = far[i]! / S * 100 / 45;
  }
  const spot = (i: number): [number, number] => [((i % S) / S * 100 - 49) / 45, (52 - Math.floor(i / S) / S * 100) / 45];
  /** Whether a place lies on the flower, or within `room` of it. */
  const on = (x: number, y: number, room = 0) => {
    for (let k = room ? 0 : 8; k < 9; k++) {
      const a = k * 0.7854, r = k < 8 ? room : 0, u = Math.round(((x + Math.cos(a) * r) * 45 + 49) / 100 * S), v = Math.round((52 - (y + Math.sin(a) * r) * 45) / 100 * S);
      if (u >= 0 && v >= 0 && u < S && v < S && far[v * S + u]! > 0) return true;
    }
    return false;
  };
  return { points: shape(out, 12, [[0, 3, 0]]), on, rim: rim.map(spot) };
}

/** The net that grows from the edges of her petals. It never crosses the flower. Knots come in the order a sound reaches them. */
type Spot = [x: number, y: number, z: number];
function crown({ gl, shape, picture }: Kit, { on, rim }: ReturnType<typeof flower>) {
  const EYE = 3.2, gap = (a: Spot, b: Spot) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]), at: Spot[] = [];
  // Where threads leave the petals: along their outer edges.
  for (let tries = 0; tries < 6000 && at.length < 64; tries++) {
    const [x, y] = rim[Math.floor(luck() * rim.length)]!, r = Math.hypot(x, y);
    if (r > 0.6 && !on(x * (1 + 0.07 / r), y * (1 + 0.07 / r)) && at.every((p) => Math.hypot(p[0] - x, p[1] - y) > 0.10)) at.push([x, y, 0]);
  }
  const roots = at.length, groups = Array.from({ length: 34 }, (): Spot => { const a = luck() * 6.2832, r = 1.05 + 1.7 * luck() ** 0.8; return [Math.cos(a) * r, Math.sin(a) * r, bell() * 1.25]; });
  const seen = (p: Spot): [number, number] => { const k = EYE / (EYE - p[2]); return [p[0] * k, p[1] * k]; };
  for (let tries = 0; tries < 40000 && at.length < roots + 640; tries++) {
    const g = groups[Math.floor(luck() * groups.length)]!, free = tries % 5 < 2, a = luck() * 6.2832, d = 0.72 + 2.2 * luck();
    const x = free ? Math.cos(a) * d : g[0] + bell() * 0.24, y = free ? Math.sin(a) * d : g[1] + bell() * 0.24, r = Math.hypot(x, y);
    const deep = Math.min(1, Math.max(0, (r - 0.85) / 0.9)), z = Math.max(-2.4, Math.min(1.75, deep * ((free ? bell() * 1.3 : g[2] + bell() * 0.3) + 0.15) + bell() * 0.08)), k = (EYE - z) / EYE;
    if (r < 3 && !on(x, y, 0.08) && at.every((p) => gap(p, [x * k, y * k, z]) > 0.075)) at.push([x * k, y * k, z]);
  }
  const clear = (a: number, b: number) => { for (let k = 1; k < 10; k++) { const t = k / 10, q = seen(at[a]!.map((v, c) => v + (at[b]![c]! - v) * t) as Spot); if ((a >= roots || t > 0.15) && (b >= roots || t < 0.85) && on(q[0], q[1])) return false; } return true; };
  const ways = new Map<number, [number, number]>(), tie = (i: number, j: number) => { if (clear(i, j)) ways.set(Math.min(i, j) * 9999 + Math.max(i, j), [i, j]); };
  at.forEach((p, i) => {
    const close = at.map((q, j) => ({ far: gap(p, q), j })).filter(({ j }) => j !== i && j >= roots).sort((a, b) => a.far - b.far);
    for (let k = 0; k < (i >= roots && i % 3 === 0 ? 3 : 2); k++) tie(i, close[k]!.j);
    if (i >= roots && i % 9 === 0) tie(i, close[14 + Math.floor(luck() * 16)]!.j);
  });
  const late: number[] = at.map((_, i) => (i < roots ? 0 : 99)), all = [...ways.values()];
  for (let moved = true; moved;) { moved = false; for (const [i, j] of all) { const d = gap(at[i]!, at[j]!); for (const [a, b] of [[i, j], [j, i]] as const) if (late[a]! + d < late[b]! - 1e-6) { late[b] = late[a]! + d; moved = true; } } }
  const most = Math.max(...late.filter((d) => d < 99)), when = late.map((d) => (d < 99 ? d / most : 9));
  // A thread sounds the pitch of the petal it grew from.
  const band = at.map((p) => Math.min(0.97, Math.max(0.03, 0.06 + 0.86 * Math.abs(Math.atan2(p[0], -p[1])) / Math.PI + bell() * 0.05))), own = at.map(luck);
  const order = at.map((_, i) => i).filter((i) => i >= roots && when[i]! <= 1).sort((a, b) => when[a]! - when[b]!);
  const knots = new Float32Array(order.flatMap((i) => [...at[i]!, when[i]!, band[i]!, own[i]!, luck()]));
  const ties = new Float32Array(all.filter(([i]) => when[i]! <= 1).flatMap(([i, j]) => { if (when[i]! > when[j]!) [i, j] = [j, i]; return [...at[i]!, when[i]!, ...at[j]!, when[j]!, (band[i]! + band[j]!) / 2, luck()]; }));
  // The same knots as a picture, for the petal's points to look up where to go.
  const map = picture(false), n = order.length, data = new Float32Array(n * 8);
  order.forEach((i, k) => { data.set([...at[i]!, when[i]!], k * 4); data.set([band[i]!, own[i]!, 0, 0], (n + k) * 4); });
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, n, 2, 0, gl.RGBA, gl.FLOAT, data);
  return { knots: n, ties: ties.length / 10, map, knotShape: shape(knots, 28, [[0, 4, 0], [1, 3, 16]], 1), tieShape: shape(ties, 40, [[0, 4, 0], [1, 4, 16], [2, 2, 32]], 1) };
}

/** How she stands in the picture: how much room she wants to each side and up, on a wide one and on a tall one, and how the lens sees her. */
export const VIEW = { fit: [1.5, 1.14], tall: [1.2, 1.5], fov: 0.42, tip: 0.04, sway: 0.13, blur: 0.06, keep: 0.018 } as const;
/** How far the net of her mind reaches. */
const MIND = 0.6;

export type Drawn = { wide: number; shape: WebGLVertexArrayObject; n: number };
/** `few`: fewer points, for a phone. */
export function petals(kit: Kit, few: boolean) {
  seed = 11;
  const { gl, points, ribbons } = kit, bud = flower(kit), grown = crown(kit, bud), much = few ? 0.55 : 1, n = (k: number) => Math.round(k * much), per = few ? 90 : 150;

  /** Fine dust in the room, out of focus near the lens. */
  const dust = points(`void main(){ int i=gl_VertexID; vec3 p=rnd3(i,1)*vec3(3.2,2.,2.4); p+=wind(p*.6)*.25; p.y=mod(p.y+T*.02*(.4+rnd(i,5))+2.,4.)-2.;
    float v=voice(rnd(i,6),length(p)*.45); put(p,.004+.007*rnd(i,4),uMain*(.10+.5*v)*(.3+rnd(i,7))); }`);
  /** The flower as a body. Each petal is a strip that turns about the heart (uOpen) and bends along its length (uCurl); script moves
      those two as springs, and uArm: how far it swings sideways, how much longer it is, how bright. uTurn is where the whole flower faces, uShift where it is. The net holds on to the petals' edges and is pulled along. */
  const BODY_OF = `uniform float uAfter, uCup, uFlash, uSeek, uOpen[5], uCurl[5]; uniform mat3 uTurn; uniform vec3 uTouch, uShift, uArm[5]; uniform vec4 uCast[3]; const float PETAL=.62; float gLit;
    const vec2 WAYS[5]=vec2[5](vec2(.03,.9995),vec2(-.9634,.2682),vec2(-.6731,-.7395),vec2(.5417,-.8406),vec2(.9766,.2149));
    vec3 strip(int k,vec2 q,float off,out vec3 n){ vec2 W=WAYS[k], S=vec2(-W.y,W.x); float u=dot(q,W), w=dot(q,S), h=smoothstep(.06,.46,u), th=uOpen[k]*h, c=uCurl[k]; c=abs(c)<.02?.02:c;
      float sw=uArm[k].x*(.7*smoothstep(.02,.5,u)+.3*u), cs=cos(sw), sn=sin(sw); W=vec2(W.x*cs-W.y*sn,W.x*sn+W.y*cs); S=vec2(-W.y,W.x); u*=1.+uArm[k].y*h;
      float L=max(0.,u-.10), ph=th+c*L, along=min(u,.10)+(sin(ph)-sin(th))/c, up=(cos(th)-cos(ph))/c, lift=uCup*w*w*h+.024*sin(w*10.+u*5.+T*1.1+float(k)*2.)*u*u+off;
      n=normalize(vec3(W*-sin(ph)-S*2.*uCup*w*h,cos(ph))); return vec3(W*(along-sin(ph)*lift)+S*w*(1.-.20*clamp(uOpen[k],0.,1.4)*h),up+cos(ph)*lift); }
    vec3 flesh(vec2 q,float off,out vec3 n){ int a=0,b=1; float A=-9.,B=-9.; vec2 d=normalize(q+1e-5); for(int i=0;i<5;i++){ float x=dot(d,WAYS[i]); if(x>A){B=A;b=a;A=x;a=i;} else if(x>B){B=x;b=i;} }
      vec3 p=strip(a,q,off,n); float r=length(q); if(r<.62){ vec3 m, o=strip(b,q,off,m); float k=.5+.5*max(smoothstep(0.,.22,A-B),smoothstep(.46,.62,r)); p=mix(o,p,k); n=normalize(mix(m,n,k)); } gLit=uArm[a].z*smoothstep(.12,.75,r); n=uTurn*n; return uTurn*p+uShift; }
    /** Light she sends into the net with a gesture: a ring that runs outward, all round or only the way she points. */
    float cast_(vec3 p){ float s=0., r=length(p.xy); for(int i=0;i<3;i++){ vec4 c=uCast[i]; if(c.w<=0.||c.z>4.) continue; float d=r-.45-c.z*1.7, on=dot(c.xy,c.xy)<.01?1.:smoothstep(.45,.95,dot(p.xy,normalize(c.xy))/max(r,.01)); s+=on*c.w*exp(-d*d*14.)*exp(-c.z*1.0); } return s; }
    /** Her voice runs over the petals first and then along the net; yours comes in by the net and ends in the heart. */
    float overPetal(float b,float r){ return mix(voice(b,r*.95*PETAL),voice(b,uAfter+(1.-r*.95)*PETAL),uMood.x); }
    float overNet(float b,float late){ return mix(voice(b,.95*PETAL+late*uAfter),voice(b,(1.-late)*uAfter),uMood.x); }
    float thought(float late,float own){ return uMood.y*pow(.5+.5*sin(late*10.-T*4.2+own*TAU),20.); }
    float reach(float late,float far){ return smoothstep(far,far-.22,late); }
    /** A touch runs over her as a ring. */
    float touched(vec2 q){ float d=length(q-uTouch.xy)-uTouch.z*1.5; return exp(-d*d*70.)*exp(-uTouch.z*1.9); }
    vec3 held(vec3 p,float late){ float near=exp(-late*8.); vec3 n; vec3 o=p+wind(p*.8)*.05+normalize(vec3(p.xy,p.z*.4+.001))*cast_(p)*.13; return near>.01?mix(o,flesh(p.xy,0.,n)+vec3(0,0,p.z),near):o; }
    /** Nothing in front of the flower crosses it. */
    float aside(vec3 p){ vec3 m=(uView*vec4(p,1.)).xyz; float r=length(m.xy/max(.2,-m.z))*uLens.x; return mix(1.,smoothstep(.62,1.02,r),smoothstep(-.05,.25,p.z)); }`;
  const living = points(`layout(location=0) in vec3 aAt; ${BODY_OF} uniform sampler2D uKnots; uniform float uKnotCount;
    void main(){ int i=gl_VertexID; float h=rnd(i,1), h2=rnd(i,2), h3=rnd(i,3), r=length(aAt.xy), a=atan(aAt.x,-aAt.y), b=.06+.86*abs(a)/3.1416, deep=sqrt(aAt.z);
      float v=overPetal(b,r), hit=touched(aAt.xy), rim=exp(-aAt.z*24.); vec3 n, p=flesh(aAt.xy,(h-.5)*.20*deep+v*.10*(.3+r)+hit*.16,n);
      vec3 to=normalize(transpose(mat3(uView))*vec3(0,0,uLens.x)-p); float side=1.-abs(dot(n,to)), vein=pow(.5+.5*sin(a*46.+sin(r*7.)*1.6),5.)*smoothstep(.1,.45,r);
      float lit=.028+.30*rim+.09*vein+.08*noise(vec3(aAt.xy*4.,T*.3))+.34*side*side+(.10+.55*uMood.w+.35*uMood.y)*exp(-r*r*9.)+v*(.16+.50*vein+.42*rim)+hit*.9+gLit*(.10+.30*rim+.26*vein)+uFlash*exp(-r*r*3.2)*(.35+.5*rim);
      float size=.0044+.0034*h3*h3; vec3 c=mix(mix(uDeep,uMain,.45+.55*r),uHot,clamp(v*.95+rim*.25+hit*.6+gLit*.4+uFlash*.6+exp(-r*r*14.)*.5,0.,1.));
      if(h>.90){ // pollen: it leaves the petals on her voice, some of it past the viewer, and comes to them on yours
        float age=fract(h2*7.+T*(.10+.13*h3)), go=mix(age,1.-age,uMood.x), was=voice(b,min(age*1.6,3.5)), push=.10+.9*was*(1.-.4*uMood.x)+.35*uMood.x+hit*.5+gLit*.35+uFlash*.5, fast=h3>.72?3.4:1.;
        p+=(n*(.45+.8*h2)+uTurn*vec3(aAt.xy/max(r,.001),0.)*(.30+.7*h3))*go*push*fast+wind(p*1.7+h2*3.)*go*(.18+.2*push);
        lit=(.09+(.62*was+.30*uMood.x)*(1.-.62*uMood.x)+gLit*.20+uFlash*.35)*pow(max(0.,sin(age*3.1416)),1.5)*(1.-.6*go)*(.3+h3); size=.0048+.008*h3*h3*h3; c=mix(uMain,uHot,h3); }
      float away=h2>.66?smoothstep(h2*.7-.3,h2*.7+.25,uMood.y*(1.-.75*uSeek)):0.; // thinking: a third of her flies out into the net, one after another
      if(away>0.){ ivec2 k=ivec2(int(rnd(i,6)*uKnotCount*.999),0); vec4 K=texelFetch(uKnots,k,0), M=texelFetch(uKnots,k+ivec2(0,1),0);
        vec3 there=held(K.xyz,K.w)+normalize(rnd3(i,7)+.001)*.09*pow(rnd(i,10),1.4); p=mix(p,there,smoothstep(0.,1.,away)); lit=mix(lit,(.10+.95*thought(K.w,M.y))*aside(there),away); size=mix(size,.0046,away); }
      put(p,size,c*lit); }`);
  const STEM = `vec2 stem(int k,float t){ vec2 a=vec2(48.3,55.), b=k==0?vec2(42.3,45.):k==1?vec2(49.5,45.):vec2(51.5,47.5), c=k==0?vec2(39.5,31.):k==1?vec2(51.5,36.):vec2(60.,42.8), d=k==0?vec2(50.,22.):k==1?vec2(58.6,30.):vec2(72.5,42.7);
      float u=1.-t; vec2 q=u*u*u*a+3.*u*u*t*b+3.*u*t*t*c+t*t*t*d; return vec2(q.x-49.,52.-q.y)/45.; }
    vec3 raised(int k,float t){ vec3 n; float beat_=uMood.w*uMood.z; return flesh(stem(k,t),(.03+.24*t*t)*(1.+.25*uMood.x+.35*beat_),n)+uTurn*wind(vec3(float(k)*3.,T*.4,t))*.035*t*t; }`;
  /** Her stamens stand up out of the cut in the crest. */
  const stamens = ribbons(`${BODY_OF} ${STEM} int K(){ return gl_InstanceID%3; } vec3 curve(float t){ int j=gl_InstanceID/3; return raised(K(),t)+uTurn*vec3(sin(float(j)*2.1+t*5.),cos(float(j)*2.1+t*5.),0.)*.0075; }
    vec3 lit(float t,out float size){ size=.0042; float v=overPetal(.25+.3*float(K()),t*.45); return mix(uMain,uHot,.3+.7*t)*(.10+.16*t+v*.8+.25*uMood.y+.7*uFlash)*smoothstep(0.,.12,t); }`);
  const anthers = points(`${BODY_OF} ${STEM} void main(){ int i=gl_VertexID, k=i%3; vec3 g=normalize(rnd3(i,1)+.001)*pow(rnd(i,4),.6); vec3 p=raised(k,1.)+uTurn*(g*vec3(.040,.030,.030)); float v=overPetal(.25+.3*float(k),.4);
      put(p,.0055+.003*rnd(i,5),mix(uMain,uHot,.6+.4*rnd(i,6))*(.22+.9*v+.4*uMood.y)); }`);
  const veins = ribbons(`layout(location=0) in vec4 aA; layout(location=1) in vec4 aB; layout(location=2) in vec2 aK; ${BODY_OF} uniform float uFar;
    vec3 curve(float t){ vec3 a=held(aA.xyz,aA.w), b=held(aB.xyz,aB.w), m=(a+b)*.5; m.xy*=1.+.10*length(a-b); return mix(mix(a,m,t),mix(m,b,t),t); }
    vec3 lit(float t,out float size){ float late=mix(aA.w,aB.w,t), v=overNet(aK.x,late)*(1.-.3*late), w=thought(late,aK.y); size=.0032+.0022*v;
      vec3 at=curve(t); float g=cast_(at); return mix(mix(uDeep,uMain,.55),uHot,clamp(v*.9+w*.5+g*.7,0.,1.))*(.045+.05*aK.y+v*v*1.15+w*.75*(1.-.6*uSeek)+g*.85)*(1.-.35*uSeek)*max(reach(late,uFar),min(1.,g)*reach(late,uFar+.35))*aside(at); }`);
  const buds = points(`layout(location=0) in vec4 aA; layout(location=1) in vec3 aK; ${BODY_OF} uniform float uFar;
    void main(){ int i=gl_VertexID, j=gl_InstanceID*41+i; float v=overNet(aK.x,aA.w)*(1.-.3*aA.w), w=thought(aA.w,aK.y); vec3 p=held(aA.xyz,aA.w); float g=cast_(p), see=max(reach(aA.w,uFar),min(1.,g)*reach(aA.w,uFar+.35))*aside(p)*(1.-.40*uSeek);
      if(i==0) put(p,.0090+.007*aK.z*aK.z+v*.006,mix(uMain,uHot,clamp(.2+v+w+g,0.,1.))*(.20+v*1.5+w*1.3+g*1.6)*see);
      else { float h=rnd(j,1); vec3 q=normalize(rnd3(j,2)+.001)*pow(h,1.4)*(.075+.10*v); put(p+q,.0040+.003*rnd(j,6),mix(uDeep,uMain,.4+h*.6)*(.07+v*.95+w*.4+g*.8)*(1.15-h)*see); } }`);


  /** A word of the search, made of the net's own light. It gathers from all round, is read, and then goes out or into the flower. */
  const word = points(`layout(location=0) in vec2 aAt; ${BODY_OF} uniform vec3 uAt; uniform vec4 uWord; uniform float uTall, uFound;
    void main(){ int i=gl_VertexID; float h=rnd(i,1), in_=smoothstep(0.,1.,clamp(uWord.x*1.5-h*.45,0.,1.)), out_=smoothstep(0.,1.,clamp(uWord.z*1.7-h*.6,0.,1.)), take=clamp(uWord.w*1.7-h*.6,0.,1.); take*=take;
      vec3 there=uFace*(vec3(aAt*uTall*(1.+.10*uWord.y),0.)+uAt), from=there+normalize(rnd3(i,2)+.001)*(.12+.55*rnd(i,5)*rnd(i,5));
      vec3 p=mix(from,there,in_)+wind(there*3.+float(i%7))*.0025; p+=(uFace*vec3(normalize(uAt.xy)*.18,0.)+wind(there*2.+h*4.)*.22)*out_;
      vec3 home=uShift+uTurn*(rnd3(i,7)*.10+vec3(0,0,.10)); p=mix(p,home,take)+uFace*vec3(-uAt.y,uAt.x,0.)*.22*sin(take*3.1416)*(h-.2);
      float lit=(.42+.55*uFound+1.35*uWord.y)*in_*(1.-out_)*(1.-smoothstep(.82,1.,take)*.9); vec4 m=uView*vec4(p,1.); float d=max(.05,-m.z), s=max(uTall*.036*uPx/d,1.15);
      gl_Position=uProj*m; gl_PointSize=s*2.; vSoft=0.; vCol=mix(mix(uMain,vec3(dot(uMain,vec3(.33))),.25),uHot*1.15,clamp(uWord.y+uFound*.7,0.,1.))*lit*uForm*.62; }`);
  /** The line of light from the petal that reaches to the word she is at. */
  const beam = ribbons(`${BODY_OF} uniform vec3 uAt; uniform vec4 uWord; uniform int uFrom; uniform float uHalf;
    vec3 curve(float t){ vec3 n, a=flesh(WAYS[uFrom]*.98,0.,n), b=uFace*(uAt+vec3(-sign(uAt.x)*uHalf*min(1.,abs(uAt.x)*1.6),0.,0.)), m=(a+b)*.5+uFace*vec3(-(b-a).y,(b-a).x,0.)*.16*(rnd(gl_InstanceID,1)-.5)*2.; return mix(mix(a,m,t),mix(m,b,t),t); }
    vec3 lit(float t,out float size){ float j=rnd(gl_InstanceID,2), run=pow(.5+.5*sin(t*7.-T*11.+j*TAU),6.); size=.0030; return mix(uMain,uHot,.6)*(.10+.75*run)*uWord.y*uSeek*smoothstep(0.,.12,t)*smoothstep(1.,.86,t); }`);

  const known = new Map<string, Drawn>();
  /** One word as points, its capitals one high, centred. */
  const cut = (text: string): Drawn => {
    const had = known.get(text);
    if (had) return had;
    const c = document.createElement("canvas"), pen = c.getContext("2d", { willReadFrequently: true })!, S = 96, cap = S * 0.727, font = `600 ${S}px "Inter Variable", "Noto Sans HK Variable", "PingFang HK", sans-serif`;
    pen.font = font;
    c.width = Math.ceil(pen.measureText(text).width) + 16;
    c.height = S * 1.5;
    pen.font = font;
    pen.fillText(text, 8, S * 1.1);
    const ink = pen.getImageData(0, 0, c.width, c.height).data, spots: number[] = [];
    for (let i = 0; i < c.width * c.height; i++) if (ink[i * 4 + 3]! > 127) spots.push(i);
    const many = Math.min(spots.length, text.replace(/\s/g, "").length * per);
    // In no order, so that a word comes together everywhere at once.
    const at = Array.from({ length: many }, (_, k) => {
      const i = spots[Math.floor(((k + Math.random()) / many) * spots.length)]!;
      return { sort: Math.random(), x: ((i % c.width) + Math.random() - c.width / 2) / cap, y: (S * 1.1 - cap / 2 - Math.floor(i / c.width) - Math.random()) / cap };
    }).sort((a, b) => a.sort - b.sort);
    const word = { shape: kit.shape(new Float32Array(at.flatMap(({ x, y }) => [x, y])), 8, [[0, 2, 0]]), n: many, wide: (c.width - 16) / cap };
    known.set(text, word);
    return word;
  };

  return {
    cut,
    draw(common: Sets & { uLens: number[] }, b: Body, words: Words<Drawn>, seek: number) {
      const own = { uAfter: 1.25, uFar: 0.12 + 1.12 * MIND, uCup: b.cup, uOpen: b.open, uCurl: b.curl, uArm: b.arm, uTurn: b.turn, uShift: b.shift, uTouch: b.touch, uCast: b.cast.flat(), uFlash: b.flash, uSeek: seek };
      dust(common, {}, n(700));
      veins(common, own, 10, grown.ties, grown.tieShape);
      buds(common, own, few ? 9 : 16, grown.knotShape, grown.knots);
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, grown.map);
      gl.activeTexture(gl.TEXTURE0);
      living(common, { ...own, uKnots: 1, uKnotCount: Math.max(24, Math.round(grown.knots * MIND)) }, n(FLOWER), bud.points);
      stamens(common, own, 28, 15);
      anthers(common, own, n(420));
      for (const o of words.out as Word<Drawn>[]) {
        const k = 1 - o.z / common.uLens[0]!, me = { ...own, uAt: [o.x * k, o.y * k, o.z], uWord: [Math.max(0, o.in / 0.8), o.look, o.gone / 0.9, Math.max(0, o.take) / 0.9], uTall: o.tall, uFound: o.found ? 1 : 0 };
        word(common, me, o.cut.n, o.cut.shape);
        if (o === words.now && b.toward >= 0) beam(common, { ...me, uFrom: b.toward, uHalf: o.wide / 2 }, 20, 3);
      }
    },
  };
}
