import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { Film, List, Maximize } from "lucide-react";
import { Button } from "glisse";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { GraphKind } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { nowMs } from "../now";
import { talk } from "../conversation/state";
import { useDark } from "../shell/dark";
import { useMe } from "../shell/session";
import { ReadNotice } from "../threads/ReadNotice";
import { hand } from "./hand";
import { Labels } from "./Labels";
import { KINDS, Listed } from "./Listed";
import { Mark } from "./Mark";
import { dated, graphOf, type Dated, type Graph, type Knot } from "./model";
import { Opened } from "./Opened";
import { Passage } from "./Passage";
import { scene, type Room, type Scene } from "./scene";
import { storyOf, tellable, wayTo } from "./story";
import { Telling } from "./Telling";
import { quoted, useRowWords, wordsOf } from "./words";

export type GraphSearch = { row?: string; tell?: string };
type Place = ((s: Scene) => void) | null;
/** How many of the newest lines from one row are drawn while it is read: a person has thousands. */
const MOST = 400;

/** What Nora holds, as cloth and thread: what happened is stitched on the ground, and threads rise from it to what she believes and means to do. */
export default function GraphPage({ search, came }: { search: GraphSearch; came: string }) {
  const root = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const drawn = useRef<Scene | null>(null);
  const places = useRef<Places>(new Map());
  /** The picture, once it holds the rows. */
  const [ready, setReady] = useState<Scene | null>(null);
  const [gone, setGone] = useState(false);
  const [listed, setListed] = useState(false);
  const [over, setOver] = useState<Dated | null>(null);
  const [kind, setKind] = useState<GraphKind | null>(null);
  const me = useMe()?.person.id ?? "";
  const read = useQuery(q.graph);
  const rows = read.data?.payload?.items;
  const graph = useMemo(() => rows && graphOf(rows, nowMs(), me), [rows, me]);
  const dark = useDark();
  const navigate = useNavigate();
  /** What had the keyboard when a row or a telling was opened. It is given back when that is closed, as soon as it shows again. */
  const from = useRef<HTMLElement | null>(null);
  const go = useCallback((to: GraphSearch) => {
    if ((to.row ?? to.tell) && !latest.current.away) from.current = document.activeElement as HTMLElement | null;
    void navigate({ to: "/graph", search: to, resetScroll: false, viewTransition: false });
  }, [navigate]);
  const open = useCallback((k: Knot | null) => go(k ? { row: k.row.id } : {}), [go]);
  // What did not come about cannot be told, and without a picture nothing can: then it is read instead.
  const asked = search.tell && !gone ? graph?.of(search.tell) : undefined;
  const told = asked && storyOf(asked).length ? asked : undefined;
  const row = search.row ?? (told ? undefined : search.tell);
  const knot = row ? graph?.of(row) : undefined;
  const away = !!(knot ?? told);
  const talking = talk.open.use();
  const words = useRowWords();
  const latest = useRef({ away, over });
  latest.current = { away, over };

  useEffect(() => {
    const s = scene(root.current!, canvas.current!, came, (at) => places.current.forEach((place) => place(at)), setGone);
    if (!s) return setGone(true);
    drawn.current = s;
    const sized = new ResizeObserver(() => s.resize(roomIn(root.current!)));
    sized.observe(root.current!);
    const off = hand(stage.current!, s, (k) => { if (!latest.current.away) setOver(k); }, (k) => { if (!latest.current.away) open(k); });
    return () => { sized.disconnect(); off(); s.close(); drawn.current = null; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (graph && drawn.current) (drawn.current.hold(graph), setReady(drawn.current)); }, [graph]);
  useEffect(() => drawn.current?.colour(), [dark]);
  useEffect(() => drawn.current?.resize(roomIn(root.current!)), [listed, ready, talking]);
  useEffect(() => drawn.current?.favour(kind && [Number(kind === "item"), Number(kind === "aggregate"), Number(kind === "claim"), Number(kind === "intention")].map((n) => 0.12 + n * 0.88) as [number, number, number, number]), [kind, ready]);

  // Under a hand a row shows all that led to it and all that came of it.
  useEffect(() => {
    const s = ready;
    if (!s || !graph || knot || told) return;
    if (!over) return s.light(null);
    const ways = [wayTo(over, "before", 160), wayTo(over, "after", 90)];
    s.light({ knots: new Map([...ways.flatMap((w) => w.knots).map((k) => [k, 1.7] as const), [over, 2.8]]), links: ways.flatMap((w) => w.links), veil: 0.24, struck: over });
  }, [over, ready, graph, knot, told]);

  // A row that is read leaves the picture with everything it is tied to, and each goes to its own words.
  useEffect(() => {
    if (!ready || !graph || !knot) return;
    setOver(null);
    const links = [...knot.before, ...knot.after.slice(-MOST)];
    ready.light({ knots: new Map([...links.map((l) => [l.from === knot ? l.to : l.from, 1.7] as const), [knot, 3.2]]), links, veil: 0.1, struck: knot, led: () => pinsIn(root.current!, graph) });
    const back = () => ready.ask();
    root.current!.addEventListener("scroll", back, true);
    return () => { root.current?.removeEventListener("scroll", back, true); ready.light(null); };
  }, [knot, ready, graph]);

  const stories = useMemo(() => (graph ? tellable(graph) : []), [graph]);
  const another = () => { const at = stories.findIndex((k) => k === told); go({ tell: stories[(at + 1) % stories.length]!.row.id }); };
  const leave = () => { ready?.light(null); ready?.all(); go({}); };

  /** What the keyboard goes back to, while it does not show yet. */
  const late = useRef<HTMLElement | null>(null);
  const giveBack = (el: HTMLElement | null) => {
    el?.focus({ preventScroll: true });
    late.current = document.activeElement === el ? null : el;
    if (late.current) stage.current?.focus({ preventScroll: true });
  };
  const was = useRef({ away, listed });
  useEffect(() => {
    const free = document.activeElement === document.body || !!root.current?.contains(document.activeElement);
    if (free && was.current.away && !away) giveBack(from.current && from.current !== document.body ? from.current : stage.current);
    else if (free && was.current.listed && !listed) root.current?.querySelector<HTMLElement>(".glistb")?.focus({ preventScroll: true });
    was.current = { away, listed };
  }, [away, listed]);

  const steps = (e: KeyboardEvent) => {
    if (!graph || !ready || knot || told) return;
    late.current = null;
    // Only what is there at the moment shown can be walked to.
    const there = (k: Knot): k is Dated => dated(k) && k.t <= ready.moment;
    const here = over ?? graph.open.find(there) ?? graph.knots.findLast(there);
    const beside = (by: 1 | -1) => { const same = graph.knots.filter((k) => k.row.kind === here?.row.kind && there(k)); return same[same.indexOf(here!) + by]; };
    const first = (k: Knot | undefined, way: "before" | "after") => k?.[way].filter((l) => l.as !== "answers").map((l) => (way === "before" ? l.from : l.to)).find(there);
    const did: Record<string, () => void> = {
      ArrowLeft: () => step(over ? beside(-1) : here), ArrowRight: () => step(over ? beside(1) : here),
      ArrowUp: () => step(over ? first(here, "after") : here), ArrowDown: () => step(over ? first(here, "before") : here),
      Enter: () => { if (over) open(over); }, Escape: () => { setOver(null); ready.all(); }, "+": () => ready.zoom(1.6, undefined, 300), "=": () => ready.zoom(1.6, undefined, 300), "-": () => ready.zoom(0.62, undefined, 300),
    };
    const step = (k: Dated | undefined) => {
      if (!k) return;
      setOver(k);
      const [x] = ready.see(k.t, k.y, k.z), { left, right } = ready.room, [width] = ready.size;
      if (x < left + 60 || x > width - right - 60) ready.look(ready.at(k, left + (width - left - right) * 0.6, ready.see(k.t, k.y, k.z)[1], {}), 420);
    };
    if (did[e.key]) (e.preventDefault(), did[e.key]!());
  };

  const far = useCallback((s: Scene) => {
    root.current?.toggleAttribute("data-far", s.eye.day < s.whole.day * 1.25 && s.wound < 0.2 && s.moment >= 0);
    if (latest.current.over && latest.current.over.t > s.moment) setOver(null);
    if (late.current && document.activeElement === stage.current) late.current.focus({ preventScroll: true });
    if (document.activeElement !== stage.current) late.current = null;
  }, []);
  const labels = useCallback((p: Place) => keep(places.current, "labels", p), []);
  const passage = useCallback((p: Place) => keep(places.current, "passage", p), []);
  useEffect(() => keep(places.current, "far", far), [far]);

  const reading = !told && knot;
  return (
    <section className="world" aria-label={t("graph.title")}>
      <div className="deck graph" ref={root} data-state={told ? "told" : reading ? "read" : "whole"} data-listed={listed || undefined} data-gone={gone || undefined} data-bare={(!graph && !!read.error) || undefined}>
        <canvas ref={canvas} aria-hidden="true" />
        <div className="gstage" ref={stage} tabIndex={0} role="group" aria-label={t("graph.stage")} onKeyDown={steps} />
        {graph && !gone && <Labels graph={graph} open={open} onScene={labels} />}
        <header className="ghead">
          <h1>{t("graph.title")}</h1>
          <p>{t("graph.lead")}</p>
        </header>
        {graph && <div className="gkinds legend" role="group" aria-label={t("graph.kinds")} onPointerLeave={() => setKind(null)}>
          {[...KINDS].reverse().map((k) => (
            <button key={k} aria-pressed={kind === k} onPointerEnter={(e) => e.pointerType !== "touch" && setKind(k)} onClick={() => setKind(kind === k ? null : k)}><Mark kind={k} />{t(`graph.kind.${k}`)}</button>
          ))}
          <span><svg className="gm open" viewBox="0 0 20 20" aria-hidden="true"><path d="M3 16C3 2 17 2 17 16" strokeWidth="2.4" strokeLinecap="round" /></svg>{t("graph.kind.open")}</span>
        </div>}
        <div className="gnote">
          <ReadNotice error={read.error} what={t("read.graph")} shownAt={read.data ? read.dataUpdatedAt : undefined} />
          {read.data?.payload?.complete === false && <p role="status">{t("graph.partly")}</p>}
          {(search.row ?? search.tell) && graph && !knot && !told && <p role="status">{t("graph.notThere")}</p>}
        </div>
        {read.data && !graph?.knots.length && <p className="nomap">{t("graph.nothing")}</p>}
        <p className="sr" aria-live="polite">{over && !reading && t("graph.heard", { what: words.what(over.row), words: wordsOf(over.row), when: words.when(over.row) })}</p>
        {over && !reading && !told && ready && <Hovered knot={over} scene={ready} />}
        <div className="gtop">
          {stories[0] && !gone && <Button variant="filled" icon={<Film aria-hidden="true" />} onClick={() => go({ tell: stories[0]!.row.id })}><span className="long">{t("graph.tell")}</span></Button>}
          <span className="sp" />
          {graph && !gone && <Button className="glistb" icon={<List aria-hidden="true" />} aria-pressed={listed} onClick={() => setListed(!listed)}><span className="word">{t("graph.list")}</span></Button>}
          {graph && !gone && <Button icon={<Maximize aria-hidden="true" />} aria-label={t("graph.all")} title={t("graph.all")} onClick={() => ready?.all()} />}
        </div>
        {graph && !gone && !told && <Passage graph={graph} scene={() => drawn.current} onScene={passage} />}
        {graph && (listed || gone) && !told && <Listed graph={graph} open={open} {...(!gone && { close: () => setListed(false) })} />}
        {reading && <Opened knot={reading} open={open} {...(!gone && { tell: (k: Knot) => go({ tell: k.row.id }) })} close={() => open(null)} />}
        {told && ready && <Telling key={told.row.id} scene={ready} knot={told} another={another} close={leave} />}
      </div>
    </section>
  );
}

/** What each part of the page wants done whenever the picture was drawn, one for each part. */
type Places = Map<string, NonNullable<Place>>;
const keep = (places: Places, name: string, p: Place) => void (p ? places.set(name, p) : places.delete(name));

/** The words of the row under a hand, beside it. */
function Hovered({ knot: k, scene: s }: { knot: Dated; scene: Scene }) {
  const words = useRowWords();
  const [x, y] = s.see(k.t, k.y, k.z), [width] = s.size;
  const flip = x > width - s.room.right - 300;
  return (
    <div className="ghover" data-flip={flip || undefined} style={{ left: x, top: Math.max(s.room.top + 40, y) }} aria-hidden="true">
      <span className="small soft">{words.what(k.row)}</span>
      <p className={quoted(k.row) ? "quoted" : undefined}>{quoted(k.row) ? t("graph.quote", { words: k.row.text! }) : wordsOf(k.row)}</p>
      <span className="small soft">{[words.when(k.row), words.ended(k.row)].filter(Boolean).join(" · ")}</span>
    </div>
  );
}

/** Where the words of each row that is read begin or end on the page, for its thread to go to. */
function pinsIn(root: HTMLElement, graph: Graph): Map<Knot, [number, number]> {
  const box = root.getBoundingClientRect(), pins = new Map<Knot, [number, number]>();
  for (const el of root.querySelectorAll<HTMLElement>("[data-pin]")) {
    const k = graph.of(el.dataset.pin!), at = el.getBoundingClientRect();
    if (k && !pins.has(k) && (at.width || at.height)) pins.set(k, [at.left + at.width / 2 - box.left, at.top + at.height / 2 - box.top]);
  }
  return pins;
}

/** What lies over the picture, so the eye looks past it. */
function roomIn(root: HTMLElement): Room {
  const box = root.getBoundingClientRect();
  const over = (name: string) => { const el = document.querySelector(name); return el && getComputedStyle(el).position === "sticky" && getComputedStyle(el).visibility !== "hidden" ? el.getBoundingClientRect() : null; };
  const wide = box.width > 759, list = wide ? root.querySelector(".glist")?.getBoundingClientRect() : null;
  return {
    left: Math.max(0, (list?.right ?? over(".rail")?.right ?? box.left) - box.left), right: Math.max(0, box.right - (over(".convo")?.left ?? box.right)),
    top: wide ? 76 : 186, bottom: wide ? 74 : 178,
  };
}
