// Whom she sees, drawn on the caller's own picture: always the marks that she is given it with, and in the nerd view all that was
// measured besides. Every number there is one that recognition worked out for that picture (/v1/voice/calls, `faces`).
import { Fragment, useEffect, useRef, useState, type CSSProperties } from "react";
import { inLanguage, t, type MessageKey } from "../i18n";
import { askWho } from "./calling";
import type { ToPage } from "./messages";

export type Faces = Extract<ToPage, { type: "faces" }>;
export type Face = Faces["faces"][number];

/** Her number for a known face and its name, as on the picture she is given. */
export const marked = ({ number, name }: Face) => (name === null ? "?" : `${number} ${name}`);
const share = (v: number) => `${v * 100}%`;
/** Where a face is on the page: the front camera's picture is shown as in a mirror, its words are not. */
export const placed = ([left, top, width, height]: Face["box"], back: boolean): CSSProperties =>
  ({ left: share(back ? left : 1 - left - width), top: share(top), width: share(width), height: share(height) });

/** How much of what was is kept to draw, in pictures. */
const KEPT = 24;
export type Past = { ways: Map<number, { x: number; y: number; like: number | null }[]>; took: number[]; pictures: number; log: { at: string; text: string }[]; here: Map<number, string | null> };
export const nothingYet = (): Past => ({ ways: new Map(), took: [], pictures: 0, log: [], here: new Map() });

/** What is drawn of the pictures so far, with one more. */
export function andThen(past: Past, { faces, took_seconds }: Faces, at: string): Past {
  const log = [...past.log], here = new Map(faces.map((f) => [f.number, f.name] as const));
  const say = (text: string) => log.push({ at, text });
  for (const f of faces) {
    if (!past.here.has(f.number)) say(t("call.nerd.found", { number: f.number }));
    if (f.name !== null && past.here.get(f.number) !== f.name) say(t("call.nerd.known", { number: f.number, name: f.name }));
    if (f.name === null && past.here.get(f.number)) say(t("call.nerd.doubted", { number: f.number }));
  }
  for (const number of past.here.keys()) if (!here.has(number)) say(t("call.nerd.lost", { number }));
  const ways = new Map(faces.map(({ number, box: [left, top, width, height], likeness }) =>
    [number, [...(past.ways.get(number) ?? []), { x: left + width / 2, y: top + height / 2, like: likeness }].slice(-KEPT)] as const));
  return { ways, here, took: [...past.took, took_seconds * 1_000].slice(-KEPT), pictures: past.pictures + 1, log: log.slice(-3) };
}

const two = (v: number | null) => (v === null ? "–" : v.toFixed(2));
/** A small line of numbers, the newest at the right, from `least` to `most`. */
function Spark({ of, least = 0, most }: { of: number[]; least?: number; most: number }) {
  const at = (v: number, i: number) => `${100 - (of.length - 1 - i) * (100 / (KEPT - 1))},${20 - 18 * Math.min(1, Math.max(0, (v - least) / (most - least)))}`;
  return <svg className="facespark" viewBox="0 0 100 21" preserveAspectRatio="none"><polyline points={of.map(at).join(" ")} /></svg>;
}

const stampFormat = inLanguage((l) => new Intl.DateTimeFormat(l, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }));

/** All of the call's pictures so far, for what is drawn of more than the newest. */
export function usePast(faces: Faces | null): Past {
  const [past, setPast] = useState(nothingYet), seen = useRef<Faces>(null);
  useEffect(() => {
    if (seen.current === faces || !faces) return;
    seen.current = faces;
    setPast((was) => andThen(was, faces, stampFormat().format(new Date())));
  }, [faces]);
  return past;
}

/** Laid over the picture, for the eye alone: who is there is said in words beneath it. */
export function Marks({ faces: { faces }, past, back, ratio, nerd }: { faces: Faces; past: Past; back: boolean; ratio: number; nerd: boolean }) {
  return (
    <div className="facemarks" data-nerd={nerd || undefined} style={{ "--ratio": ratio } as CSSProperties} aria-hidden="true">
      {nerd && (
        <svg className="faceways" viewBox="0 0 1 1" preserveAspectRatio="none">
          {faces.map((f) => <polyline key={f.number} data-known={f.name !== null || undefined} points={(past.ways.get(f.number) ?? []).map(({ x, y }) => `${back ? x : 1 - x},${y}`).join(" ")} />)}
        </svg>
      )}
      {faces.map((f) => (
        <div key={f.number} className="facemark" data-known={f.name !== null || undefined} data-low={f.box[1] < 0.12 || undefined} data-side={(back ? f.box[0] : 1 - f.box[0] - f.box[2]) > 0.5 || undefined} style={placed(f.box, back)}>
          <b>{marked(f)}{nerd && f.likeness !== null && <small className="mono"> {two(f.likeness)}</small>}</b>
          {nerd && <>
            <i /><i /><i /><i />
            {/* Beside one face there is room for all of it; of several it stands in the table alone. */}
            {faces.length === 1 && <dl className="mono">{MEASURED.map(([key, of]) => <Fragment key={key}><dt>{t(key)}</dt><dd>{of(f)}</dd></Fragment>)}</dl>}
            {f.likeness !== null && <Spark of={(past.ways.get(f.number) ?? []).flatMap(({ like }) => like ?? [])} most={1} />}
          </>}
        </div>
      ))}
    </div>
  );
}

/** Over each face she does not know, a press to say who it is; one that was named so can be named anew. */
export function Unknown({ faces: { faces }, back, ratio, asked }: { faces: Faces; back: boolean; ratio: number; asked: number | null }) {
  return (
    <div className="facemarks" style={{ "--ratio": ratio } as CSSProperties}>
      {faces.filter((f) => f.name === null || f.by_caller).map((f) => (
        <button key={f.number} type="button" className="facepress" style={placed(f.box, back)} aria-pressed={asked === f.number} aria-label={f.name === null ? t("call.who.press", { number: f.number }) : t("call.who.anew", { name: f.name })} onClick={() => askWho(f.number)} />
      ))}
    </div>
  );
}

const MEASURED: [MessageKey, (f: Face) => string][] = [
  ["call.nerd.by", (f) => t(`call.nerd.by.${f.joined}`)],
  ["call.nerd.likeness", (f) => two(f.likeness)],
  ["call.nerd.steady", (f) => two(f.steady)],
  ["call.nerd.turn", (f) => (f.turn > 0 ? "+" : "") + two(f.turn)],
  ["call.nerd.seen", (f) => `×${f.pictures}`],
  ["call.nerd.sharpness", (f) => String(Math.round(f.sharpness))],
  ["call.nerd.score", (f) => two(f.score)],
  ["call.nerd.size", (f) => `${f.size} px`],
];

/** What was measured of everybody in the newest picture, how long that took and what has happened. */
export function Readings({ faces: { faces, took_seconds }, past }: { faces: Faces; past: Past }) {
  const named = faces.filter((f) => f.name !== null).length;
  return (
    <div className="facereadings mono" aria-hidden="true">
      <p>{[["faces", faces.length], ["named", named], ["pictures", past.pictures], ["took", `${Math.round(took_seconds * 1_000)} ms`]].map(([of, is]) => <span key={of}>{t(`call.nerd.${of}` as MessageKey)} <b>{is}</b></span>)}</p>
      <Spark of={past.took} most={Math.max(100, ...past.took)} />
      {faces.length > 1 && (
        <table>
          <thead><tr><th />{MEASURED.map(([key]) => <th key={key}>{t(key)}</th>)}</tr></thead>
          <tbody>{faces.map((f) => <tr key={f.number} data-known={f.name !== null || undefined}><th>{marked(f)}</th>{MEASURED.map(([key, of]) => <td key={key}>{of(f)}</td>)}</tr>)}</tbody>
        </table>
      )}
      <ol>{past.log.map(({ at, text }, i) => <li key={`${at}${i}${text}`}><span>{at}</span> {text}</li>)}</ol>
    </div>
  );
}
