import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { LngLat, Person } from "../api/proposed";
import { cameraFor, lngLat, merc } from "../map/frame";
import { nowMs } from "../now";
import { onPaper, useDark } from "../shell/dark";
import { useOffline } from "../shell/online";
import { Avatar } from "../shell/people";
import type { Taken } from "../map/still";

/** Somebody, a place, or with `pin` whatever the page puts there. */
export type Mark = { at: LngLat; person?: Person | null; key: string; pin?: ReactNode };
type Props = {
  points: LngLat[]; marks?: Mark[]; closest?: number; tilt?: boolean; margin?: number; foot?: number; still?: boolean; children?: ReactNode;
  /** A way through the picture, as its corners there. */
  way?: { through: LngLat[]; drawn: (corners: Spot[]) => string };
  /** What stands there when the map cannot be drawn, or on paper that did not wait for it. */
  none?: (late: boolean) => ReactNode;
};
export type Spot = [number, number];

/** Pins that would cover each other, moved apart by as little as it takes. */
function apart(spots: Spot[], gap: number): Spot[] {
  const at = spots.map(([x, y]): Spot => [x, y]);
  for (let round = 0; round < 40; round++) for (let i = 1; i < at.length; i++) for (let j = 0; j < i; j++) {
    const [a, b] = [at[i]!, at[j]!];
    const [dx, dy] = [a[0] - b[0] || 0.01 * (i - j), a[1] - b[1]];
    const far = Math.hypot(dx, dy), push = (gap - far) / 2;
    if (push <= 0) continue;
    a[0] += (dx / far) * push; a[1] += (dy / far) * push;
    b[0] -= (dx / far) * push; b[1] -= (dy / far) * push;
  }
  return at;
}

const quarterHour = (ms: number) => Math.round(ms / 900_000) * 900_000;

/** A still of the city with people or a pin on it. Tilted, it looks across one place. `foot` is kept clear for words. */
export function CityPicture({ points: now, marks = [], closest = 15.4, tilt = false, margin = 26, foot = margin, still = false, children, way, none }: Props) {
  const held = useSteady(now);
  const points = still ? held : now;
  const box = useRef<HTMLSpanElement>(null);
  const [size, setSize] = useState<[number, number] | null>(null);
  const [picture, setPicture] = useState<(Taken & { dark: boolean }) | null>(null);
  const [failed, setFailed] = useState(false);
  const dark = useDark();
  const paper = onPaper.use();
  const offline = useOffline();
  const [at] = useState(() => quarterHour(nowMs()));
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => { const [w, h] = [el.clientWidth, el.clientHeight]; if (w) setSize((was) => (was?.[0] === w && was[1] === h ? was : [w, h])); };
    const seen = new ResizeObserver(measure);
    seen.observe(el);
    // One far down a long page is not reported on until somebody comes near it.
    measure();
    return () => seen.disconnect();
  }, []);
  const key = JSON.stringify(points);
  const camera = useMemo(() => {
    if (!size) return null;
    const room = { top: margin, right: margin, bottom: foot, left: margin };
    const c = cameraFor(points, size[0], size[1], room, closest, tilt ? 52 : 0, tilt ? -18 : 0);
    const zoom = Math.floor(c.zoom * 20) / 20;
    return { ...c, zoom, y: c.y + (foot - margin) / 2 / (512 * 2 ** zoom) };
  }, [key, size, closest, tilt, margin, foot]); // eslint-disable-line react-hooks/exhaustive-deps
  // Looking across several places, only the map can say where each one came to lie.
  const leaning = tilt && points.length > 1;
  const asked = leaning ? JSON.stringify([...marks.map((m) => m.at), ...(way?.through ?? [])]) : "[]";
  useEffect(() => {
    if (!camera || !size || offline) return;
    let gone = false;
    setFailed(false);
    void import("../map/still")
      .then(({ still }) => still({ centre: lngLat(camera.x, camera.y), zoom: camera.zoom, pitch: camera.pitch, bearing: camera.bearing, width: size[0], height: size[1], dark, at, closest, spots: JSON.parse(asked) as LngLat[], ...(leaning && { clear: margin }) }))
      .then((taken) => gone || setPicture({ ...taken, dark }), () => gone || setFailed(true));
    return () => { gone = true; };
  }, [camera, size, dark, at, offline, asked, closest, leaning, margin]);
  const scale = camera ? 512 * 2 ** camera.zoom : 0;
  const flat = (at: LngLat): Spot => {
    if (!camera || !size) return [0, 0];
    const p = merc(at);
    return tilt ? [size[0] / 2, size[1] / 2] : [(p.x - camera.x) * scale + size[0] / 2, (p.y - camera.y) * scale + size[1] / 2];
  };
  const found = leaning ? picture?.spots : camera && size ? [...marks.map((m) => m.at), ...(way?.through ?? [])].map(flat) : undefined;
  const spots = found?.length === marks.length + (way?.through.length ?? 0) ? found : undefined;
  const pinned = spots && (marks[0]?.pin ? apart(spots.slice(0, marks.length), 32) : spots);
  return (
    <span className="picture" ref={box} data-drawing={(!failed && !offline && picture?.dark !== dark) || undefined}>
      {picture && <img src={picture.url} alt="" className="swap" data-dark={picture.dark || undefined} />}
      {spots && way && <svg className="way" aria-hidden="true"><path d={way.drawn(spots.slice(marks.length))} /></svg>}
      {pinned && marks.map((m, i) => {
        const [x, y] = pinned[i]!;
        const beside = marks.filter((o) => !m.pin && o.at[0] === m.at[0] && o.at[1] === m.at[1]);
        const side = m.pin ? 0 : (beside.indexOf(m) - (beside.length - 1) / 2) * 20;
        return (
          <span key={m.key} className="dot" style={{ transform: `translate(${x + side}px,${y}px)` }}>
            {m.pin ?? (m.person ? <Avatar person={m.person} /> : <i />)}
          </span>
        );
      })}
      {!picture && (failed || offline ? none?.(false) : paper && none?.(true))}
      {children}
    </span>
  );
}

/** Points that move, kept until one leaves the picture, so it is not taken again at every step. */
function useSteady(points: LngLat[]): LngLat[] {
  const [held, setHeld] = useState(points);
  const inside = (p: LngLat) => [0, 1].every((i) => {
    const line = held.map((h) => h[i]!);
    return p[i]! > Math.min(...line) - 0.001 && p[i]! < Math.max(...line) + 0.001;
  });
  const left = points.length !== held.length || !points.every(inside);
  useEffect(() => { if (left) setHeld(points); });
  return held;
}
