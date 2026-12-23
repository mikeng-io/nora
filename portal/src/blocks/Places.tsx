import { useEffect, useState, type ReactNode } from "react";
import type { LngLat } from "../api/proposed";
import { CityPicture, type Spot } from "../circle/CityPicture";
import { t } from "../i18n";
import { extent, type Extent } from "../map/extent";
import type { Props } from "./blocks";
import { Marked, Near, Words } from "./shared";

type Place = Props<"Map">["places"][number];
type Pin = { key: number; sign: string; name: string; at: LngLat };

/** How far the portal's map reaches: undefined until that is known, null when it could not be read. */
function useReach(asked: boolean): Extent | null | undefined {
  const [reach, setReach] = useState<Extent | null>();
  useEffect(() => {
    if (!asked) return;
    let gone = false;
    extent().then((e) => gone || setReach(e), () => gone || setReach(null));
    return () => { gone = true; };
  }, [asked]);
  return reach;
}
const inside = ([west, south, east, north]: Extent, [lng, lat]: LngLat) => lng >= west && lng <= east && lat >= south && lat <= north;
const spot = (p: Place | undefined): LngLat | null => (p?.lat === undefined || p.lng === undefined ? null : [p.lng, p.lat]);

type Rest = "lateMap" | "noMap" | "offMap" | "some" | null;
/** What is to be said of the places that are not on the map. Until it is known how far that reaches they are still to come. */
const Missing = ({ rest, some }: { rest: Rest; some: "block.partOffMap" | "block.stopsOffMap" }) => rest && (
  <p className={rest === "lateMap" ? "small soft late" : "small soft"} data-drawing={rest === "lateMap" || undefined}>{t(rest === "some" ? some : `block.${rest}`)}</p>
);

/** Those of the places that the map holds, each with the sign it is drawn with, and what is to be said of the rest once that is known. */
function usePins(places: (Place | undefined)[], sign: (i: number) => string): { pins: Pin[]; rest: Rest } {
  const spots = places.filter(spot).length, reach = useReach(spots > 0);
  const pins = places.flatMap((p, i): Pin[] => { const at = spot(p); return reach && at && inside(reach, at) ? [{ key: i, sign: sign(i), name: p!.name, at }] : []; });
  return { pins, rest: !spots || pins.length === spots ? null : reach === undefined ? "lateMap" : reach === null ? "noMap" : pins.length ? "some" : "offMap" };
}

const straight = (at: Spot[]) => `M${at.map(([x, y]) => `${x} ${y}`).join("L")}`;
/** From stop to stop in a soft line: it says what comes next, and not by which street. */
function soft(at: Spot[]): string {
  return at.slice(1).reduce((d, to, i) => {
    const from = at[i]!, before = at[i - 1] ?? from, after = at[i + 2] ?? to;
    const lean = (a: Spot, b: Spot, c: Spot, way: number) => `${a[0] + (way * (c[0] - b[0])) / 6} ${a[1] + (way * (c[1] - b[1])) / 6}`;
    return `${d}C${lean(from, before, to, 1)} ${lean(to, from, after, -1)} ${to[0]} ${to[1]}`;
  }, `M${at[0]![0]} ${at[0]![1]}`);
}

type Chosen = { on: number | null; choose: (key: number | null) => void };
/** The city with a sign on each place. The signs repeat what the words beside them say, so a screen reader is given those. */
function Ground({ pins, way, loose = false, on, choose }: { pins: Pin[]; way: LngLat[]; loose?: boolean } & Chosen) {
  return (
    <div className="bk-ground" aria-hidden="true">
      <Near high={0}>
        <CityPicture
          points={[...pins.map((p) => p.at), ...way]} tilt margin={44} closest={15.2} none={(late) => <span className={late ? "bk-lost late" : "bk-lost"}>{t(late ? "block.lateMap" : "block.noMap")}</span>}
          way={way.length > 1 ? { through: way, drawn: loose ? soft : straight } : undefined}
          marks={pins.map((p) => ({ key: String(p.key), at: p.at, pin: (
            <span className={loose ? "bk-pin" : "bk-pin set"} data-on={on === p.key || undefined} onPointerEnter={() => choose(p.key)} onPointerLeave={() => choose(null)} onClick={() => choose(p.key)}>{p.sign}</span>
          ) }))}
        />
      </Near>
    </div>
  );
}

const answering = (key: number, { choose }: Chosen) => ({ onPointerEnter: () => choose(key), onPointerLeave: () => choose(null), onFocus: () => choose(key), onBlur: () => choose(null) });

/** A, B, C and on to Z, AA, AB. */
export const letter = (i: number): string => (i < 26 ? String.fromCharCode(65 + i) : letter(Math.floor(i / 26) - 1) + letter(i % 26));

export function Places({ props: { caption, places, route } }: { props: Extract<Props<"Map">, { places: unknown }> }) {
  const { pins, rest } = usePins(places, letter);
  const [on, choose] = useState<number | null>(null);
  const way = (route ?? []).map((p): LngLat => [p.lng, p.lat]);
  return (
    <figure className="bk-map">
      {pins.length > 0 && <Ground pins={pins} way={way} on={on} choose={choose} />}
      <figcaption dir="auto">{caption}</figcaption>
      <ul className="bk-tags">
        {places.map((p, i) => {
          const pin = pins.find((q) => q.key === i);
          return <li key={i} dir="auto" className={pin ? "tag answers" : "tag"} data-on={on === i || undefined} {...(pin && answering(i, { on, choose }))}>{pin && <b>{pin.sign}</b>}{p.name}</li>;
        })}
      </ul>
      <Missing rest={rest} some="block.partOffMap" />
    </figure>
  );
}

/** Stops one after another. Those with a place lie on a map beside them, and a stop and its number there answer each other. */
export function Plan({ props: { stops } }: { props: Props<"Plan"> }) {
  const { pins, rest } = usePins(stops.map((s) => s.place), (i) => String(i + 1));
  const [on, choose] = useState<number | null>(null);
  const placed = stops.some((s) => s.place);
  const knot = (i: number): ReactNode => (pins.some((p) => p.key === i)
    ? <button type="button" className="bk-pin" data-on={on === i || undefined} aria-label={t("block.onMap", { stop: stops[i]!.title })} aria-pressed={on === i} {...answering(i, { on, choose })} onClick={() => choose(i)}>{i + 1}</button>
    : placed ? <span className="bk-pin">{i + 1}</span> : <i className="bk-knot" />);
  return (
    <div className={pins.length ? "bk-plan mapped" : placed ? "bk-plan" : "bk-plan timed"}>
      <ol>
        {stops.map((s, i) => {
          const where = s.place && !s.title.toLowerCase().includes(s.place.name.toLowerCase()) ? s.place.name : null;
          return (
            <li key={i} data-on={on === i || undefined} onPointerEnter={() => choose(i)} onPointerLeave={() => choose(null)}>
              {knot(i)}
              {s.when && !placed && <span className="bk-when" dir="auto">{s.when}</span>}
              <div dir="auto">
                <b>{s.title}<Marked mark={s.mark} /></b>
                {s.when && placed && <span className="small soft">{s.when}</span>}
                {where && <span className="small soft" dir="auto">{where}</span>}
                {s.text && <Words text={s.text} />}
                {s.who && <ul className="bk-tags">{s.who.map((p, j) => <li key={j} className="tag" dir="auto">{p}</li>)}</ul>}
              </div>
            </li>
          );
        })}
      </ol>
      {pins.length > 0 && <Ground pins={pins} way={pins.map((p) => p.at)} loose on={on} choose={choose} />}
      <Missing rest={rest} some="block.stopsOffMap" />
    </div>
  );
}
