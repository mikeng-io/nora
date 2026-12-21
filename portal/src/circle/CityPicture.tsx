import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { LngLat, Person } from "../api/proposed";
import { cameraFor, lngLat, merc } from "../map/frame";
import { nowMs } from "../now";
import { useDark } from "../shell/dark";
import { useOffline } from "../shell/online";
import { Avatar } from "../shell/people";

export type Mark = { at: LngLat; person?: Person | null; key: string };
type Props = { points: LngLat[]; marks?: Mark[]; closest?: number; tilt?: boolean; margin?: number; foot?: number; still?: boolean; children?: ReactNode };

const quarterHour = (ms: number) => Math.round(ms / 900_000) * 900_000;

/** A still of the city with people or a pin on it. Tilted, it looks across one place. `foot` is kept clear for words. */
export function CityPicture({ points: now, marks = [], closest = 15.4, tilt = false, margin = 26, foot = margin, still = false, children }: Props) {
  const held = useSteady(now);
  const points = still ? held : now;
  const box = useRef<HTMLSpanElement>(null);
  const [size, setSize] = useState<[number, number] | null>(null);
  const [picture, setPicture] = useState<string | null>(null);
  const dark = useDark();
  const offline = useOffline();
  const [at] = useState(() => quarterHour(nowMs()));
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const seen = new ResizeObserver(() => el.clientWidth && setSize([el.clientWidth, el.clientHeight]));
    seen.observe(el);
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
  useEffect(() => {
    if (!camera || !size || offline) return;
    let gone = false;
    void import("../map/still")
      .then(({ still }) => still({ centre: lngLat(camera.x, camera.y), zoom: camera.zoom, pitch: camera.pitch, bearing: camera.bearing, width: size[0], height: size[1], dark, at }))
      .then((url) => gone || setPicture(url), () => {});
    return () => { gone = true; };
  }, [camera, size, dark, at, offline]);
  const scale = camera ? 512 * 2 ** camera.zoom : 0;
  return (
    <span className="picture" ref={box}>
      {picture && <img src={picture} alt="" className="swap" />}
      {camera && size && marks.map((m) => {
        const p = merc(m.at);
        const [x, y] = tilt ? [size[0] / 2, size[1] / 2] : [(p.x - camera.x) * scale + size[0] / 2, (p.y - camera.y) * scale + size[1] / 2];
        const beside = marks.filter((o) => o.at[0] === m.at[0] && o.at[1] === m.at[1]);
        const side = (beside.indexOf(m) - (beside.length - 1) / 2) * 20;
        return (
          <span key={m.key} className="dot" style={{ transform: `translate(${x + side}px,${y}px)` }}>
            {m.person ? <Avatar person={m.person} /> : <i />}
          </span>
        );
      })}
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
