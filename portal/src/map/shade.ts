// The shadows buildings throw on the ground, turning with the sun. Every wall is one instance,
// pushed along the sun's direction by its height on the GPU, so moving the sun costs nothing.
import { VectorTile } from "@mapbox/vector-tile";
import type { CustomLayerInterface, CustomRenderMethodInput, Map as LibreMap } from "maplibre-gl";
import { PbfReader } from "pbf";
import { instances, program, type Instances, type Rgb } from "./gl";
import { tiles } from "./library";
import { LOW, TALLEST } from "./paper";
import type { Sun } from "./sun";

const VERTEX = `
layout(location=0) in vec4 wall;
layout(location=1) in vec2 rise;
uniform mat4 matrix;
uniform vec2 away;
void main() {
  int v = gl_VertexID;
  float end = (v == 1 || v == 4 || v == 5) ? 1. : 0.;
  float top = (v == 2 || v == 3 || v == 5) ? 1. : 0.;
  vec2 p = mix(wall.xy, wall.zw, end) + away * mix(rise.x, rise.y, top);
  gl_Position = matrix * vec4(p, 0., 1.);
}`;
const FRAGMENT = `
uniform vec3 ink;
out vec4 colour;
void main() { colour = vec4(ink, 1.); }`;

/** The equator in metres, and a shadow's longest reach before it stops meaning anything. */
const EQUATOR = 40_075_016.68;
const REACH = 700;

type Tile = { z: number; x: number; y: number; walls: Instances | null };

export class Shade implements CustomLayerInterface {
  id = "shade";
  type = "custom" as const;
  terrainTileRevision = 0;
  private map: LibreMap | null = null;
  private gl: WebGL2RenderingContext | null = null;
  private brush: ReturnType<typeof program> | null = null;
  private held = new Map<string, Tile>();
  private zoom = 14;
  private away: [number, number] = [0, 0];
  private ink: Rgb = [1, 1, 1];
  private loading = 0;
  /** A metre on the ground as a fraction of the whole map, at this latitude. */
  private metre = 1 / EQUATOR;
  on = true;
  private hushed = false;

  onAdd(map: LibreMap, gl: WebGL2RenderingContext) {
    this.map = map;
    this.gl = gl;
    this.metre = 1 / (EQUATOR * Math.cos((map.getCenter().lat * Math.PI) / 180));
    this.brush = program(gl, VERTEX, FRAGMENT, ["matrix", "away", "ink"]);
    map.on("moveend", this.gather);
    this.gather();
  }

  onRemove() {
    this.map?.off("moveend", this.gather);
    for (const t of this.held.values()) this.drop(t);
    this.held.clear();
    this.map = null;
  }

  get ready() { return this.loading === 0; }

  /** Turn the shadows to a sun: `ink` is the ground in shade, `lit` the ground without it. */
  setSun(sun: Sun, ink: Rgb, lit: Rgb) {
    const strength = Math.min(1, Math.max(0, (sun.altitude * 180) / Math.PI / 9));
    const length = 1 / Math.tan(Math.max(sun.altitude, 0.12));
    this.away = [-Math.sin(sun.azimuth) * length * this.metre, Math.cos(sun.azimuth) * length * this.metre];
    this.ink = ink.map((v, i) => lit[i]! + (v - lit[i]!) * strength) as Rgb;
    this.changed();
  }

  /** Under the city there is no sun, so nothing throws a shadow. */
  quiet(hushed: boolean) {
    if (hushed === this.hushed) return;
    this.hushed = hushed;
    this.changed();
  }

  private changed() {
    this.terrainTileRevision += 1;
    this.map?.triggerRepaint();
  }

  /** Fetch the walls of the tiles in view, nearest first, and forget those long left behind. */
  gather = () => {
    const map = this.map;
    if (!map || !this.on || map.getZoom() < 13) return;
    this.zoom = map.getZoom() >= 15 ? 15 : 14;
    const n = 2 ** this.zoom;
    const unit = ([lng, lat]: [number, number]): [number, number] => [
      ((lng + 180) / 360) * n,
      ((1 - Math.asinh(Math.tan((lat * Math.PI) / 180)) / Math.PI) / 2) * n,
    ];
    const b = map.getBounds();
    const [w, north] = unit([b.getWest(), b.getNorth()]);
    const [e, south] = unit([b.getEast(), b.getSouth()]);
    const [cx, cy] = unit(map.getCenter().toArray());
    const wanted: [number, number][] = [];
    for (let x = Math.floor(w); x <= e; x++) for (let y = Math.floor(north); y <= south; y++) wanted.push([x, y]);
    wanted.sort((p, q) => Math.hypot(p[0] + 0.5 - cx, p[1] + 0.5 - cy) - Math.hypot(q[0] + 0.5 - cx, q[1] + 0.5 - cy));
    for (const [x, y] of wanted.slice(0, 20)) void this.fetch(this.zoom, x, y);
    for (const [key, t] of this.held) {
      if (this.held.size <= 64) break;
      if (t.walls) (this.drop(t), this.held.delete(key));
    }
  };

  private async fetch(z: number, x: number, y: number) {
    const key = `${z}/${x}/${y}`;
    if (this.held.has(key)) return;
    const tile: Tile = { z, x, y, walls: null };
    this.held.set(key, tile);
    this.loading += 1;
    try {
      const answer = await tiles.getZxy(z, x, y);
      if (answer && this.gl && this.map) {
        const data = walls(answer.data);
        if (data.length) tile.walls = instances(this.gl, data, [4, 2]);
        this.changed();
      }
    } catch {
      this.held.delete(key);
    } finally {
      this.loading -= 1;
    }
  }

  private drop(t: Tile) {
    if (!t.walls || !this.gl) return;
    this.gl.deleteVertexArray(t.walls.vao);
    this.gl.deleteBuffer(t.walls.buffer);
  }

  /** The darker of ground and shade is kept, so shadows that cross do not add up. */
  private draw(gl: WebGL2RenderingContext, matrixOf: (t: Tile) => Float32Array | null) {
    if (!this.on || this.hushed || !this.brush) return;
    gl.useProgram(this.brush.p);
    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.CULL_FACE);
    gl.enable(gl.BLEND);
    gl.blendEquation(gl.MIN);
    gl.uniform3fv(this.brush.at.ink!, this.ink);
    for (const t of this.held.values()) {
      const matrix = t.z === this.zoom && t.walls ? matrixOf(t) : null;
      if (!matrix || !t.walls) continue;
      const n = 2 ** t.z;
      gl.uniformMatrix4fv(this.brush.at.matrix!, false, matrix);
      gl.uniform2f(this.brush.at.away!, this.away[0] * n, this.away[1] * n);
      gl.bindVertexArray(t.walls.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, t.walls.count);
    }
    gl.bindVertexArray(null);
    gl.blendEquation(gl.FUNC_ADD);
  }

  render = (gl: WebGL2RenderingContext | WebGLRenderingContext, { defaultProjectionData }: CustomRenderMethodInput) => {
    const m = Array.from(defaultProjectionData.mainMatrix as ArrayLike<number>);
    this.draw(gl as WebGL2RenderingContext, (t) => {
      const s = 1 / 2 ** t.z;
      const out = new Float32Array(16);
      for (let r = 0; r < 4; r++) {
        out[r] = m[r]! * s;
        out[4 + r] = m[4 + r]! * s;
        out[8 + r] = m[8 + r]!;
        out[12 + r] = m[r]! * t.x * s + m[4 + r]! * t.y * s + m[12 + r]!;
      }
      return out;
    });
  };

  /** With hills on, the same shadows are drawn into the ground's own picture and lie on the slope. */
  renderToTerrainTile = (gl: WebGL2RenderingContext, { tileID }: { tileID: { canonical: { z: number; x: number; y: number } } }) => {
    const { z, x, y } = tileID.canonical;
    this.draw(gl, (t) => {
      const s = 2 ** (z - t.z);
      const [left, up] = [t.x * s - x, t.y * s - y];
      const reach = REACH * this.metre * 2 ** z;
      if (left > 1 + reach || up > 1 + reach || left + s < -reach || up + s < -reach) return null;
      return new Float32Array([2 * s, 0, 0, 0, 0, -2 * s, 0, 0, 0, 0, 1, 0, 2 * left - 1, 1 - 2 * up, 0, 1]);
    });
  };
}

/** Every wall in a tile as its two ends, in fractions of the tile, with its foot and top in metres. */
function walls(data: ArrayBuffer): Float32Array {
  const layer = new VectorTile(new PbfReader(data)).layers.buildings;
  const out: number[] = [];
  for (let i = 0; i < (layer?.length ?? 0); i++) {
    const f = layer!.feature(i);
    if (f.type !== 3 || f.properties.kind === "address") continue;
    const height = Number(f.properties.height ?? LOW), foot = Number(f.properties.min_height ?? 0);
    const top = height > TALLEST ? LOW : height;
    for (const ring of f.loadGeometry()) {
      for (let j = 1; j < ring.length; j++) {
        const [a, b] = [ring[j - 1]!, ring[j]!];
        out.push(a.x / f.extent, a.y / f.extent, b.x / f.extent, b.y / f.extent, foot, top);
      }
    }
  }
  return new Float32Array(out);
}
