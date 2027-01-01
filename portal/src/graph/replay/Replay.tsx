// What Nora came to understand lately, played on the cloth itself: her thread goes back to what people
// said, ties it together and sews what she took from it, and hangs what she means to do over the days to come.
import { ChevronLeft, ChevronRight, Pause, Play, RotateCcw, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { hex, personRgb, type Rgb } from "../../map/gl";
import { t } from "../../i18n";
import { useDark } from "../../shell/dark";
import { Avatar, hue, useNames } from "../../shell/people";
import { still, watch, type Ease } from "../../thread/pace";
import { clock, writer } from "../../time";
import type { Held } from "../holdings";
import { DAY, mattersOf, type Graph, type Knot } from "../model";
import { aimOf, DEEP } from "../story";
import { beyond, called, width } from "../../threads/called";
import { Copy } from "../../threads/sent";
import { threadTime } from "../../threads/when";
import { nowMs } from "../../now";
import { quoted, useRowWords, Words, wordsOf } from "../words";
import { chaptersOf, knotsOf, type Chapter } from "./chapters";
import { filmOf, ROW, type Film, type Worded } from "./film";
import { clamp, ease as soft } from "./paths";
import { letters, sew } from "./sewn";
import { onPage, seen, yarnOn, type Drawing } from "./yarn";

/** Of so many matters what they came from is read, before it is settled which of them are told. */
const ASKS = 8;
const weekday = writer({ weekday: "short", day: "numeric" });
/** The picture is never made of more dots than this across. */
const DOTS = 1_920;

/** The page's own colours. */
function colours(el: HTMLElement, dark: boolean) {
  const of = (name: string): Rgb => { el.style.color = `var(${name})`; const c = getComputedStyle(el).color.match(/[\d.]+/g)!.map(Number); el.style.color = ""; return [c[0]! / 255, c[1]! / 255, c[2]! / 255]; };
  // Her words are read on light cloth, whatever the page is like around it.
  return { person: (id: string) => personRgb(hue(id), false), petal: hex("#BB6954"), copper: hex("#AF5321"), indigo: dark ? hex("#324575") : of("--indigo"), warm: hex("#DF7358"), bright: hex("#DB6A22"), cool: hex("#8FA6E4"), lamp: (id: string) => personRgb(hue(id), true) };
}

export function Replay({ held, open, close }: { held: Held; open: (k: Knot) => void; close: () => void }) {
  const graph = held.graph.use(), came = held.came.use(), trouble = held.trouble.use(), dark = useDark();
  const box = useRef<HTMLDivElement>(null), canvas = useRef<HTMLCanvasElement>(null), when = useRef<HTMLParagraphElement>(null), over = useRef<HTMLDivElement>(null);
  const [there, setThere] = useState(false), [shape, setShape] = useState(0), [lettered, setLettered] = useState("");
  const words = useRowWords(), names = useNames();

  useEffect(() => {
    let left = false;
    const matters = mattersOf(held.graph.get()).slice(0, ASKS);
    void Promise.all(matters.map(async (k) => { await held.follow(k, 1); await held.follow(aimOf(k), DEEP); })).catch(() => {}).then(() => { if (!left) setThere(true); });
    return () => { left = true; };
  }, [held]);
  // Which words there are is known once they came.
  const told = useRef<Told | null>(null);
  // What plays goes on as it was chosen for as long as it stands, whatever else comes meanwhile.
  const chapters = useMemo(() => (!there ? [] : told.current && stands(told.current, graph) ? told.current.chapters : chaptersOf(graph)), [there, graph, came]);
  useEffect(() => held.say(knotsOf(chapters)), [held, chapters]);
  // An address that is opened when there is no news leads to the graph itself.
  useEffect(() => { if (there && !chapters.length) close(); }, [there, chapters, close]);
  const read = chapters.length > 0 && knotsOf(chapters).every((k) => k.read);
  // The same matters in the same words are the same film.
  const same = read ? [...knotsOf(chapters).map((k) => k.row.id + says(k)), ...chapters.map((c) => `${c.aim.row.id} ${c.comes?.knot.row.id} ${c.comes?.over}`)].join("\n") : "";
  useEffect(() => {
    if (!same) return;
    let left = false;
    void letters(chapters.flatMap((c) => [wordsOf(c.belief), wasCalled(c.belief) ?? ""]), getComputedStyle(box.current!).getPropertyValue("--display")).then(() => { if (!left) setLettered(same); });
    return () => { left = true; };
  }, [same]);
  const film = useMemo(() => {
    if (!same || lettered !== same || !shape) return null;
    told.current = { chapters, lines: new Map(knotsOf(chapters).map((k) => [k.row.id, says(k)])) };
    return make(graph, chapters, getComputedStyle(box.current!).getPropertyValue("--display"), shape, dark);
  }, [same, lettered, shape, dark]);

  const [at, setAt] = useState(0), [playing, setPlaying] = useState(() => !still()), [ended, setEnded] = useState(false);
  const run = useRef({ t: 0, playing, seek: null as number | null });
  run.current.playing = playing;
  const stop = film?.stops[at];

  useEffect(() => {
    box.current?.focus({ preventScroll: true });
    document.documentElement.dataset.telling = "";
    return () => { delete document.documentElement.dataset.telling; };
  }, []);
  useEffect(() => {
    const out = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.defaultPrevented) close(); };
    document.addEventListener("keydown", out);
    return () => document.removeEventListener("keydown", out);
  }, [close]);

  const drawing = useRef<Drawing | null>(null);
  useEffect(() => {
    const on = canvas.current!, lost = () => close();
    // A device that refuses a part of it is told of, and leads back like one that cannot draw at all.
    try { drawing.current = yarnOn(on); } catch (e) { reportError(e); }
    // Where it cannot be drawn there is nothing to play, nor once the browser takes the surface away.
    if (!drawing.current) close();
    on.addEventListener("webglcontextlost", lost);
    const sized = new ResizeObserver(([e]) => setShape(Math.round((e!.contentRect.width / Math.max(1, e!.contentRect.height)) * 8) / 8));
    sized.observe(box.current!);
    return () => { sized.disconnect(); on.removeEventListener("webglcontextlost", lost); drawing.current?.close(); drawing.current = null; };
  }, []);

  useEffect(() => {
    const brush = drawing.current;
    if (!film || !brush) return;
    brush.hold(film, colours(canvas.current!, dark));
    const els = [...over.current!.children] as HTMLElement[], still_ = still();
    let frame = 0, last = 0, less: Ease = 0, breath = 0, told = "", shown = -1, over_ = false;
    const felt = watch((level) => { less = level; });
    const paint = (now: number) => {
      frame = requestAnimationFrame(paint);
      const { clientWidth: w = 0, clientHeight: h = 0 } = box.current ?? {};
      // While the page is folded away there is nothing to draw on, and one more frame may come once it is gone.
      if (!w || !h) return;
      const gap = last ? now - last : 16, r = run.current;
      last = now;
      if (document.hidden) return;
      felt(gap);
      const dt = Math.min(gap, 60) / 1000;
      if (r.seek !== null) (r.t = r.seek, r.seek = null);
      else if (still_) return;
      else if (r.playing) r.t = Math.min(film.ends, r.t + dt);
      if (!still_) breath += dt;
      const i = Math.max(0, film.stops.findLastIndex((s) => r.t >= s.from));
      if (i !== shown) setAt((shown = i));
      if (over_ !== r.t >= film.ends) setEnded((over_ = r.t >= film.ends));

      const ratio = Math.min(devicePixelRatio, 2, DOTS / w) * [1, 0.7, 0.5][less]!;
      brush.fit(Math.round(w * ratio), Math.round(h * ratio));
      const shot = film.at(r.t), see = seen(shot.eye, shot.look, w / h);
      brush.draw(shot, see, breath, less > 0);

      const day = r.t < film.stops.at(-1)!.from + 0.6 && r.t > 1.8 ? clock(new Date(graph.zero + (graph.present + shot.day) * DAY).toISOString()) : "";
      if (day !== told) when.current!.textContent = told = day;
      box.current!.toggleAttribute("data-night", shot.night > 0.72);
      const taken: [number, number, number, number][] = [];
      film.labels.forEach((l, n) => {
        const el = els[n]!, shows = soft(l.from, l.from + 0.35, r.t) * (1 - soft(l.to - 0.35, l.to, r.t));
        if (shows < 0.004) { if (el.style.visibility !== "hidden") el.style.visibility = "hidden"; return; }
        let [px, py, d] = l.kind === "who" ? atLeft(see, l.z, w < 700 ? 0.05 : 0.07) : onPage(see, l.at);
        px *= w; py *= h;
        const { offsetWidth: ow, offsetHeight: oh } = el;
        if (l.kind === "said") (px += 18, py -= oh + 34);
        else if (l.kind === "plan") (px -= ow / 2, py -= oh + (r.t > film.stops.at(-1)!.from ? 26 : 54));
        else if (l.kind === "belief") py -= oh + 6;
        else if (l.kind === "note") (px = clamp(px, 16, Math.max(16, w - ow - 16)), py = Math.min(py, h - oh - 92));
        else if (l.kind === "day") (px -= ow / 2);
        else py -= oh + 6;
        const out = d < 0.5 || (l.kind === "day" || l.kind === "who" || l.kind === "belief" ? px < 8 || (l.kind === "day" && w >= 700 && px < w * 0.07 + 64) || px + ow > w - 8 || py < (l.kind === "belief" ? 8 : 58) || py > h - 90 : px < -ow || px > w || py < -oh || py > h);
        if (l.kind === "said" || l.kind === "plan") (px = clamp(px, 12, Math.max(12, w - ow - 12)), py = clamp(py, 58, h - oh - 96));
        if (!out && (l.kind === "said" || l.kind === "plan")) {
          // What would lie over another moves up beside it.
          for (const [ax, ay, bx] of taken) if (px < bx + 6 && px + ow > ax - 6 && py < ay + oh && py + oh > ay - 6) py = ay - oh - 6;
          taken.push([px, py, px + ow, py + oh]);
        }
        el.style.visibility = out ? "hidden" : "visible";
        el.style.opacity = String(shows);
        el.style.transform = `translate(${px.toFixed(1)}px,${py.toFixed(1)}px)`;
      });
    };
    run.current.seek = still_ ? film.stops[Math.min(at, film.stops.length - 1)]!.at : run.current.t;
    frame = requestAnimationFrame(paint);
    return () => cancelAnimationFrame(frame);
  }, [film]);

  const go = (to: number) => {
    if (!film) return;
    const i = clamp(to, 0, film.stops.length - 1);
    run.current.seek = still() ? film.stops[i]!.at : film.stops[i]!.from;
    setAt(i);
  };
  // Where nothing moves it is stepped through, and there is nothing to stop.
  const toggle = () => { if (still()) return go(ended ? 0 : at + 1); if (ended) go(0); setPlaying(ended || !playing); };
  const keys = (e: React.KeyboardEvent) => {
    const did = { ArrowRight: () => go(at + 1), ArrowLeft: () => go(at - 1), Escape: close, " ": toggle }[e.key];
    if (!did || (e.key === " " && e.target !== e.currentTarget)) return;
    e.preventDefault();
    e.stopPropagation();
    did();
  };
  /** When it takes place, is due or ended. */
  const whenOf = (k: Knot) => words.ended(k.row) ?? (k.matter && threadTime(k.matter, nowMs()));
  const said = stop?.knot && t("graph.heard", { what: words.what(stop.knot.row), when: (stop.says === "plan" ? whenOf(stop.knot) : words.ended(stop.knot.row)) ?? words.when(stop.knot.row), words: wordsOf(stop.knot) });
  return (
    <div className="greplay" ref={box} tabIndex={-1} role="group" aria-label={t("graph.replay")} onKeyDown={keys} data-there={film ? "" : undefined}>
      <canvas ref={canvas} aria-hidden="true" />
      <div ref={over}>
        {film?.labels.map((l, i) => (
          l.kind === "said" ? <p key={i} className="gsaid"><Avatar person={speaker(l.knot)} /><span className="gbubble">{seenIn(l.knot) ? <Copy picture={seenIn(l.knot)!} name={wordsOf(l.knot)} /> : <span><Words k={l.knot} /></span>}</span></p>
            : l.kind === "belief" ? <p key={i} className="gheld">{words.what(l.knot.row)}</p>
              : l.kind === "note" ? <p key={i} className="gtold">{noteBefore(l.knot, noteOf(l.knot)) && <s>{noteBefore(l.knot, noteOf(l.knot))}</s>}<span>{noteOf(l.knot)}</span></p>
              : l.kind === "plan" ? <button key={i} className="ghangs" data-over={l.over || undefined} onClick={() => open(l.aim)}><b>{wordsOf(l.knot)}</b>{l.moved ? <s>{clock(l.knot.row.before!.due_at!)}</s> : <span>{whenOf(l.knot)}</span>}</button>
                : l.kind === "who" ? <p key={i} className="gof">{names([graph.people.get(l.id)!])}</p>
                  : <p key={i} className="gof gday">{weekday().format(l.ms)}</p>
        ))}
      </div>
      {!film && trouble > 0 && <p className="gwait" role="status">{t("graph.trouble")}</p>}
      <p className="gat mono" ref={when} aria-hidden="true" />
      <p className="sr" aria-live="polite">{said}</p>
      <div className="greel">
        {(ended || !still()) && <button className="ib" onClick={toggle} aria-label={t(ended ? "graph.tellAgain" : playing ? "circle.pause" : "graph.go")}>{ended ? <RotateCcw className="i" aria-hidden="true" /> : playing ? <Pause className="i" aria-hidden="true" /> : <Play className="i" aria-hidden="true" />}</button>}
        <button className="ib" onClick={() => go(at - 1)} disabled={!at} aria-label={t("graph.back")}><ChevronLeft className="i" aria-hidden="true" /></button>
        <ol>
          {film?.stops.map((s, i) => (
            <li key={i} className={s.says === "plan" ? "will" : undefined} data-done={i <= at || undefined}>
              <button aria-current={i === at ? "step" : undefined} aria-label={s.knot ? wordsOf(s.knot) : t("graph.all")} onClick={() => go(i)} />
            </li>
          ))}
        </ol>
        <button className="ib" onClick={() => go(at + 1)} disabled={!film || at === film.stops.length - 1} aria-label={t("graph.forth")}><ChevronRight className="i" aria-hidden="true" /></button>
        <button className="ib" onClick={close} aria-label={t("graph.leaveStory")}><X className="i" aria-hidden="true" /></button>
      </div>
    </div>
  );
}

/** What is told, and what each row of it said when the film was made. */
type Told = { chapters: Chapter[]; lines: Map<string, string> };
const says = (k: Knot) => [wordsOf(k), noteOf(k), wasCalled(k), noteBefore(k, noteOf(k)), k.row.before?.due_at].join("\n");
/** Whether every row of it is still there and says the same, as far as that is read. */
const stands = ({ lines }: Told, graph: Graph) => [...lines].every(([id, line]) => { const k = graph.of(id); return !!k && (!k.read || says(k) === line); });
/** Who said it; somebody who can no longer be named is still somebody. */
const speaker = ({ row }: Knot) => row.people.find((p) => p.id === row.by) ?? { id: row.by!, name: null };
/** The picture that somebody sent without a word. */
const seenIn = (k: Knot) => (quoted(k) ? null : k.row.attached.find((a) => a.picture)?.picture ?? null);
/** What a belief says beyond its name, and what it said there before, where that was something else. */
const noteOf = (k: Knot) => beyond(k.row, wordsOf(k))[0] ?? null;
const noteBefore = ({ row: { before } }: Knot, now: string | null) => { const was = before && beyond(before, called(before) ?? "")[0]; return was && was !== now ? was : null; };
/** What it was called before, where that was something else. */
const wasCalled = (k: Knot) => { const was = k.row.before && called(k.row.before); return was && was !== wordsOf(k) ? was : null; };

function make(graph: Graph, chapters: Chapter[], font: string, shape: number, dark: boolean): Film {
  const sewn = (text: string) => sew(text, font, shape < 0.9 ? 5.4 : 9.5, ROW);
  return filmOf(graph, chapters, chapters.map(({ belief }): Worded => {
    const was = wasCalled(belief), note = noteOf(belief), before = noteBefore(belief, note);
    return { now: sewn(wordsOf(belief)), was: was ? sewn(was) : null, reads: note ? Math.min(5, 0.5 + (Math.min(width(note), 170) + Math.min(width(before ?? ""), 110) * 0.6) * 0.022) : 0 };
  }), { shape, dark });
}
/** Where a lane passes a line down the page, so many parts of it from the left. */
function atLeft(m: Float32Array, z: number, part: number): [number, number, number] {
  const c = part * 2 - 1, x = (c * (m[11]! * z + m[15]!) - (m[8]! * z + m[12]!)) / (m[0]! - c * m[3]!);
  return onPage(m, [x, 0.1, z]);
}
