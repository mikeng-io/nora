// Routes over the city: a line of steady width on screen, solid by road and dotted by rail,
// clear where it is in sight and faint where a building stands before it.
import type { CustomLayerInterface, CustomRenderMethodInput, Map as LibreMap } from "maplibre-gl";
import type { LngLat } from "../api/proposed";
import { merc } from "./frame";
import { instances, program, type Instances, type Rgb } from "./gl";

const VERTEX = `
layout(location=0) in vec4 from;
layout(location=1) in vec4 to;
uniform mat4 matrix;
uniform vec2 size;
uniform float width;
out float run;
out float side;
void main() {
  int v = gl_VertexID;
  float end = (v == 1 || v == 4 || v == 5) ? 1. : 0.;
  side = (v == 2 || v == 3 || v == 5) ? 1. : -1.;
  vec4 a = matrix * vec4(from.xyz, 1.), b = matrix * vec4(to.xyz, 1.);
  const float near = 1e-4;
  if (a.w < near && b.w < near) { gl_Position = vec4(2., 2., 2., 1.); return; }
  if (a.w < near) a = mix(a, b, (near - a.w) / (b.w - a.w));
  if (b.w < near) b = mix(b, a, (near - b.w) / (a.w - b.w));
  vec2 dir = (b.xy / b.w - a.xy / a.w) * size;
  float l = length(dir);
  dir = l > 0. ? dir / l : vec2(1., 0.);
  vec4 p = end > .5 ? b : a;
  p.xy += vec2(-dir.y, dir.x) * side * width / size * p.w;
  run = mix(from.w, to.w, end);
  gl_Position = p;
}`;
const FRAGMENT = `
in float run;
in float side;
uniform vec4 colour;
uniform vec2 span;
uniform float width;
uniform float dot_every;
uniform float dot_px;
out vec4 ink;
void main() {
  if (run < span.x || run > span.y) discard;
  float edge = 1. - smoothstep(width * .5 - .8, width * .5, abs(side) * width * .5);
  if (dot_every > 0.) {
    float u = (fract(run / dot_every) - .5) * dot_px;
    float r = width * .5;
    edge = 1. - smoothstep(r - .8, r, length(vec2(u, side * r)));
  }
  ink = vec4(colour.rgb, 1.) * colour.a * edge;
}`;

const STEP = 25;
const HOVER = 5;

export type Route = {
  key: string; line: LngLat[]; run: number[]; colour: Rgb; width: number; dotted: boolean;
  /** The stretch drawn, in metres along the line. */
  since: number; until: number; opacity: number;
};
type Held = { route: Route; origin: { x: number; y: number }; walls: Instances | null; grounded: boolean };

export class Routes implements CustomLayerInterface {
  id = "routes";
  type = "custom" as const;
  renderingMode = "3d" as const;
  private map: LibreMap | null = null;
  private gl: WebGL2RenderingContext | null = null;
  private brush: ReturnType<typeof program> | null = null;
  private held = new Map<string, Held>();

  onAdd(map: LibreMap, gl: WebGL2RenderingContext) {
    this.map = map;
    this.gl = gl;
    this.brush = program(gl, VERTEX, FRAGMENT, ["matrix", "size", "width", "colour", "span", "dot_every", "dot_px"]);
  }

  onRemove() {
    for (const h of this.held.values()) this.drop(h);
    this.held.clear();
    this.map = null;
  }

  /** Show exactly these routes. A line already held is only re-inked, never built again. */
  set(routes: Route[]) {
    const keep = new Set(routes.map((r) => r.key));
    for (const [key, h] of this.held) if (!keep.has(key)) (this.drop(h), this.held.delete(key));
    for (const route of routes) {
      const h = this.held.get(route.key);
      if (h) h.route = route;
      else this.held.set(route.key, { route, origin: merc(route.line[0]!), walls: null, grounded: false });
    }
    this.map?.triggerRepaint();
  }

  /** Hills arrive after the first picture; lay the lines on them again. */
  reground() {
    for (const h of this.held.values()) h.grounded = false;
    this.map?.triggerRepaint();
  }

  private drop(h: Held) {
    if (!h.walls || !this.gl) return;
    this.gl.deleteVertexArray(h.walls.vao);
    this.gl.deleteBuffer(h.walls.buffer);
    h.walls = null;
  }

  private build(h: Held) {
    this.drop(h);
    const { line, run } = h.route;
    const metre = 1 / (40_075_016.68 * Math.cos((line[0]![1] * Math.PI) / 180));
    const points: number[][] = [];
    const add = (at: LngLat, r: number) => {
      const { x, y } = merc(at);
      const up = this.map?.getTerrain() ? (this.map.queryTerrainElevation(at) ?? 0) : 0;
      points.push([x - h.origin.x, y - h.origin.y, (up + HOVER) * metre, r]);
    };
    line.forEach((p, i) => {
      if (i) {
        const [q, a, b] = [line[i - 1]!, run[i - 1]!, run[i]!];
        const n = Math.ceil((b - a) / STEP);
        for (let k = 1; k < n; k++) add([q[0] + ((p[0] - q[0]) * k) / n, q[1] + ((p[1] - q[1]) * k) / n], a + ((b - a) * k) / n);
      }
      add(p, run[i]!);
    });
    const data = points.slice(1).flatMap((p, i) => [...points[i]!, ...p]);
    h.walls = data.length ? instances(this.gl!, new Float32Array(data), [4, 4]) : null;
    h.grounded = true;
  }

  render = (context: WebGL2RenderingContext | WebGLRenderingContext, { defaultProjectionData }: CustomRenderMethodInput) => {
    if (!this.brush || !this.map || !this.held.size) return;
    const gl = context as WebGL2RenderingContext;
    const { p, at } = this.brush;
    const m = Array.from(defaultProjectionData.mainMatrix as ArrayLike<number>);
    const canvas = this.map.getCanvas();
    const pixel = (512 * 2 ** this.map.getZoom()) / (40_075_016.68 * Math.cos((this.map.getCenter().lat * Math.PI) / 180));
    gl.disable(gl.CULL_FACE);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.depthMask(false);
    for (const h of this.held.values()) {
      if (!h.grounded) this.build(h);
      if (!h.walls || h.route.opacity < 0.01) continue;
      gl.useProgram(p);
      const { route, origin } = h;
      const moved = new Float32Array(m);
      for (let r = 0; r < 4; r++) moved[12 + r] = m[r]! * origin.x + m[4 + r]! * origin.y + m[12 + r]!;
      gl.uniformMatrix4fv(at.matrix!, false, moved);
      gl.uniform2f(at.size!, canvas.clientWidth, canvas.clientHeight);
      gl.uniform1f(at.width!, route.width);
      gl.uniform2f(at.span!, route.since, route.until);
      const gap = route.width * 2.4;
      gl.uniform1f(at.dot_every!, route.dotted ? gap / pixel : 0);
      gl.uniform1f(at.dot_px!, gap);
      gl.bindVertexArray(h.walls.vao);
      for (const [test, opacity] of [[false, 0.45], [true, 1]] as const) {
        if (test) (gl.enable(gl.DEPTH_TEST), gl.depthFunc(gl.LEQUAL));
        else gl.disable(gl.DEPTH_TEST);
        gl.uniform4f(at.colour!, ...route.colour, route.opacity * opacity);
        gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, h.walls.count);
      }
    }
    gl.bindVertexArray(null);
    gl.depthMask(true);
  };
}
