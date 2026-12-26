import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { Film, List, Maximize, Minus, Plus, X } from "lucide-react";
import { Button } from "glisse";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Spinner } from "@portal/ui/spinner";
import type { Holding, HoldingKind } from "../api/holdings";
import { inLanguage, t } from "../i18n";
import { talk } from "../conversation/state";
import { useDark } from "../shell/dark";
import { night } from "../shell/theme";
import { useMe } from "../shell/session";
import { store } from "../shell/store";
import { ReadNotice } from "../threads/ReadNotice";
import { Card } from "./Card";
import { Going, useMatters } from "./Going";
import { hand } from "./hand";
import { breakOff, coming, FARTHEST, graphQuery, openingQuery, WINDOW } from "./holdings";
import { Labels } from "./Labels";
import { KINDS, Listed } from "./Listed";
import { Mark } from "./Mark";
import { mattersOf, type Graph, type Knot } from "./model";
import { Only } from "./Only";
import { Opened } from "./Opened";
import { Passage } from "./Passage";
import { Pattern } from "./Pattern";
import { scene, type Room, type Scene } from "./scene";
import { tellable, wayTo } from "./story";
import { Telling } from "./Telling";
import { useRowWords, wordsOf } from "./words";

/** One row that is read or told, and whose rows, or of which room, are looked at alone. */
export type GraphSearch = { row?: string | undefined; tell?: string | undefined; who?: string | undefined; room?: string | undefined };
type Place = ((s: Scene) => void) | null;
/** How many of the rows around a pointer have their words read before it gets to them. */
const AROUND = 30;
/** Until the first read there is no graph. */
const none = store<Graph | null>(null), quiet = store(0), stands = store(false);
const number = inLanguage((l) => new Intl.NumberFormat(l));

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
  const [over, setOver] = useState<Knot | null>(null);
  // Under a pointer a kind is lit for as long as it is there; pressed, until it is pressed again.
  const [hovered, setHovered] = useState<HoldingKind | null>(null);
  const [pinned, setPinned] = useState<HoldingKind | null>(null);
  const read = useQuery(graphQuery(useMe()?.person.id ?? "", search.row)), client = useQueryClient();
  useEffect(() => () => breakOff(client), [client]);
  // Before there is a picture a row whose address was opened is read by itself.
  const opening = useQuery(openingQuery).data, held = read.data ?? opening?.(), rows = (held?.graph ?? none).use();
  const graph = read.data ? rows : null, trouble = (held?.trouble ?? quiet).use(), back = (held?.back ?? stands).use();
  // That there is nothing is said only of what was read, and that more is read only while it is.
  const bare = graph?.knots.length === 0, end = !!graph && graph.since <= -FARTHEST, lacks = !!graph && (!graph.whole || (bare && !end && !back));
  // Whatever shows words is drawn again when some came.
  (held?.came ?? quiet).use();
  const dark = useDark(), which = night.use();
  const navigate = useNavigate();
  /** What had the keyboard when a row or a telling was opened. It is given back when that is closed, as soon as it shows again. */
  const from = useRef<HTMLElement | null>(null);
  const { who, room } = search;
  const go = useCallback((next: GraphSearch, instead = false) => {
    // What alone is looked at stays so through whatever is opened from it.
    const to = { ...(who && { who }), ...(room && { room }), ...next };
    if ((to.row ?? to.tell) && !latest.current.away) from.current = document.activeElement as HTMLElement | null;
    void navigate({ to: "/graph", search: to, replace: instead, resetScroll: false, viewTransition: false });
  }, [navigate, who, room]);
  const open = useCallback((k: Knot | null) => go(k ? { row: k.row.id } : {}), [go]);
  // Without a picture nothing can be told: then it is read instead. A row beyond the picture is read alone.
  const id = search.row ?? search.tell;
  const [alone, setAlone] = useState<{ id: string; there: boolean }>();
  const asked = id ? rows?.of(id) : undefined;
  const told = search.row || gone || !graph ? undefined : asked, knot = search.row || gone ? asked : undefined;
  /** The row that was just read by itself: opening it does not read it again. */
  const just = useRef<string>(undefined);
  useEffect(() => {
    // Nothing is told before there is a picture to tell it on.
    if (!held || !id || asked || (!search.row && !gone && !graph)) return;
    let left = false;
    just.current = id;
    held.one(id).then((k) => {
      if (left) return;
      setAlone({ id, there: !!k });
      // What only held another row is told as that one, which has an address of its own.
      if (k && k.row.id !== id) go(id === search.row ? { row: (just.current = k.row.id) } : { tell: k.row.id }, true);
    }, () => {});
    return () => { left = true; };
  }, [held, id, asked, gone, !graph]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { just.current = undefined; }, [asked]);
  const away = !!asked;
  const matters = useMatters();
  useEffect(() => held?.name(matters.known), [held, matters.known]);
  useEffect(() => held?.only(who ? (r: Holding) => r.by === who || r.people.some((p) => p.id === who) : room ? (r: Holding) => r.room?.id === room : null), [held, who, room]);
  const going = useMemo(() => matters.shown.filter((m) => (!who || m.people.some((p) => p.id === who)) && (!room || m.room?.id === room)), [matters.shown, who, room]);
  const talking = talk.open.use();
  const words = useRowWords();
  const latest = useRef({ away, over, held });
  latest.current = { away, over, held };

  useEffect(() => {
    const s = scene(root.current!, canvas.current!, came, {
      drawn: (at) => places.current.forEach((place) => place(at)), gave: setGone, reached: (day) => latest.current.held?.earlier(day),
    });
    // The page is fitted to its room also where nothing can be drawn.
    const sized = new ResizeObserver(() => { const room = fitted(root.current!); s?.resize(room); });
    sized.observe(root.current!);
    if (!s) return (setGone(true), () => sized.disconnect());
    drawn.current = s;
    const off = hand(stage.current!, s, (k, around = []) => { if (!latest.current.away) (setNamed(false), setOver(k), latest.current.held?.say(around.slice(0, AROUND), false)); }, (k) => { if (!latest.current.away) open(k); });
    // The threads to a row that is read go along when its page is scrolled.
    root.current!.addEventListener("scroll", s.ask, true);
    return () => { sized.disconnect(); off(); s.close(); drawn.current = null; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (graph) drawn.current?.hold(graph);
    else drawn.current?.bare();
    // Nor is one spoken of that may not be seen any more.
    setOver((k) => (k && graph?.of(k.row.id) === k ? k : null));
    setReady(graph ? drawn.current : null);
  }, [graph]);
  useEffect(() => held?.came.subscribe(() => drawn.current?.ask()), [held]);
  useEffect(() => drawn.current?.colour(), [dark, which]);
  useEffect(() => { const room = fitted(root.current!); drawn.current?.resize(room); }, [listed, ready, talking]);
  // A row that is read or told lights its own, whatever kind it is.
  const kind = told || knot ? null : hovered ?? pinned;
  useEffect(() => drawn.current?.favour(kind && [Number(kind === "item"), Number(kind === "aggregate"), Number(kind === "claim"), Number(kind === "intention")].map((n) => 0.12 + n * 0.88) as [number, number, number, number]), [kind, ready]);

  // Under a hand a row shows all that led to it and all that came of it. One that is read leaves the picture with
  // everything it is tied to, and each goes to its own words. A telling lights its own.
  useEffect(() => {
    if (!ready || !graph || told) return;
    if (knot) {
      setOver(null);
      const links = [...knot.before, ...knot.after];
      return ready.light({ knots: new Map([...links.map((l) => [l.from === knot ? l.to : l.from, 1.7] as const), [knot, 3.2]]), links, veil: 0.07, struck: knot, led: () => pinsIn(root.current!, graph) });
    }
    if (!over) return ready.light(null);
    held!.say([over, ...over.before.map((l) => l.from), ...over.after.map((l) => l.to)]);
    const ways = [wayTo(over, "before", 160), wayTo(over, "after", 90)];
    ready.light({ knots: new Map([...ways.flatMap((w) => w.knots).map((k) => [k, 1.7] as const), [over, 2.8]]), links: ways.flatMap((w) => w.links), veil: 0.24, struck: over });
  }, [over, ready, graph, held, knot, told, knot?.before.length]);

  // A matter that is pointed at by its name is lit in the picture like one that is pointed at there.
  const [named, setNamed] = useState(false);
  const light = useCallback((anchor: string | null) => { setNamed(!!anchor); if (!latest.current.away) setOver((anchor && latest.current.held?.graph.get().knots.find((k) => k.row.id === anchor)) || null); }, []);
  const openMatter = useCallback((anchor: string) => go({ row: anchor }), [go]);
  const stories = useMemo(() => (graph ? tellable(graph) : []), [graph]);
  const next = stories[(stories.findIndex((k) => k === told) + 1) % (stories.length || 1)];
  const leave = useCallback(() => go({}), [go]);
  // A telling leaves the eye close by and the moment drawn back. However it is left, by the page's way back too, all of it shows again.
  const telling = useRef(false);
  useEffect(() => {
    if (telling.current && !told) ready?.all();
    telling.current = !!told;
  }, [told, ready]);
  const kinds = useMemo(() => KINDS.filter((kind) => graph?.knots.some((k) => k.row.kind === kind)), [graph]);
  const hers = kinds.length > 0 && !kinds.some((k) => k === "item" || k === "aggregate");
  // With nothing held there is nothing to look at or to move: only the title and why it is empty.
  const why = bare && !lacks && !trouble && <p role="status">{t(end ? "graph.nothing" : "graph.nothingLately")}</p>;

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
    // Only what is there at the moment shown, and is not stepped back, can be walked to.
    const there = (k: Knot) => k.t <= ready.moment && !k.faint;
    const here = over ?? mattersOf(graph).find(there) ?? graph.knots.findLast(there);
    const beside = (by: 1 | -1) => { const same = graph.knots.filter((k) => k.row.kind === here?.row.kind && there(k)); return same[same.indexOf(here!) + by]; };
    const first = (k: Knot | undefined, way: "before" | "after") => k?.[way].map((l) => (way === "before" ? l.from : l.to)).find(there);
    const did: Record<string, () => void> = {
      ArrowLeft: () => step(over ? beside(-1) : here), ArrowRight: () => step(over ? beside(1) : here),
      ArrowUp: () => step(over ? first(here, "after") : here), ArrowDown: () => step(over ? first(here, "before") : here),
      Enter: () => { if (over) open(over); }, Escape: () => { setOver(null); ready.all(); }, "+": () => nearer(1.6), "=": () => nearer(1.6), "-": () => nearer(0.62),
    };
    // The row that was walked to stays where it is.
    const nearer = (by: number) => { const on = over && ready.see(over.t, over.y, over.z); ready.zoom(by, on?.[0], 300, on?.[1]); };
    const step = (k: Knot | undefined) => {
      if (!k) return;
      setOver(k);
      held!.earlier(k.t);
      const [x] = ready.see(k.t, k.y, k.z), { left, right } = ready.room, [width] = ready.size;
      if (x < left + 60 || x > width - right - 60) ready.look(ready.at(k, left + (width - left - right) * 0.6, ready.see(k.t, k.y, k.z)[1], {}), 420);
    };
    if (did[e.key]) (e.preventDefault(), did[e.key]!());
  };

  const far = useCallback((s: Scene) => {
    const near = s.eye.day >= s.whole.day * 1.25 || !s.now;
    root.current?.toggleAttribute("data-near", near);
    root.current?.toggleAttribute("data-far", !near && s.wound < 0.2);
    if (latest.current.over && latest.current.over.t > s.moment) setOver(null);
    if (late.current && document.activeElement === stage.current) late.current.focus({ preventScroll: true });
    if (document.activeElement !== stage.current) late.current = null;
  }, []);
  const labels = useCallback((p: Place) => keep(places.current, "labels", p), []);
  const passage = useCallback((p: Place) => keep(places.current, "passage", p), []);
  const hovering = useCallback((p: Place) => keep(places.current, "hover", p), []);
  useEffect(() => keep(places.current, "far", far), [far]);

  const reading = !told && knot;
  return (
    <section className="world" aria-label={t("graph.title")}>
      <div className="deck graph" ref={root} data-state={told ? "told" : reading ? "read" : "whole"} data-listed={listed || undefined} data-gone={gone || undefined} data-bare={!graph || bare || undefined} data-first={(why && end) || undefined}>
        <canvas ref={canvas} aria-hidden="true" />
        <div className="gstage" ref={stage} tabIndex={0} role="group" aria-label={t("graph.stage")} onKeyDown={steps} />
        {held && graph && !gone && !bare && <Labels held={held} open={open} who={who} pick={(by) => go({ who: by ?? undefined, room: undefined })} onScene={labels} />}
        {(why && end || (!graph && !read.error && !asked)) && <Pattern waits={!graph} />}
        <header className="ghead">
          <h1>{t("graph.title")}</h1>
          {graph ? (bare ? why : <p>{t(hers ? "graph.leadHers" : "graph.lead")}</p>) : !read.error && <Coming />}
          {!bare && !gone && <Going matters={going} every={!!matters.known && !who && !room && new Set(going.map((m) => m.unit)).size < 2} waits={matters.known === undefined} lit={over?.row.id} light={light} open={openMatter} />}
        </header>
        {graph && !bare && <div className="gkinds legend" role="group" aria-label={t("graph.kinds")} onPointerLeave={() => setHovered(null)}>
          {[...kinds].reverse().map((k) => (
            <button key={k} aria-pressed={pinned === k} onPointerEnter={(e) => e.pointerType !== "touch" && setHovered(k)} onClick={() => setPinned(pinned === k ? null : k)}><Mark kind={k} />{t(`graph.kind.${k}`)}</button>
          ))}
          <span><svg className="gm open" viewBox="0 0 20 20" aria-hidden="true"><path d="M3 16C3 2 17 2 17 16" strokeWidth="2.4" strokeLinecap="round" /></svg>{t("graph.kind.open")}</span>
        </div>}
        <div className="gnote">
          {graph && (who || room) && !told && !reading && <Only who={who} room={room} graph={graph} back={back} clear={() => go({ who: undefined, room: undefined })} />}
          <ReadNotice error={read.error} what={t("read.graph")} shownAt={read.data ? read.dataUpdatedAt : undefined} />
          {trouble > 0 && <p role="status">{t("graph.trouble")}</p>}
          {lacks && <p role="status">{t("graph.partly")}</p>}
          {id && !asked && alone?.id === id && !alone.there && (
            <p className="gmiss" role="status"><span>{t("graph.notThere")}</span><button className="ib" onClick={() => go({})} aria-label={t("graph.close")}><X className="i" aria-hidden="true" /></button></p>
          )}
        </div>
        <p className="sr" aria-live="polite">{over?.read && !reading && t("graph.heard", { what: words.what(over.row), words: wordsOf(over), when: words.when(over.row) })}</p>
        {back && !bare && graph && graph.since > -WINDOW && <p className="sr" role="status">{t("graph.readingOlder")}</p>}
        {over && !reading && !told && ready && <Card knot={over} aside={named} came={held!.came.get()} scene={ready} onScene={hovering} />}
        {!bare && <div className="gtop">
          {stories[0] && !gone && <Button variant="filled" icon={<Film aria-hidden="true" />} aria-label={t("graph.tell")} onClick={() => go({ tell: stories[0]!.row.id })}><span className="long">{t("graph.tell")}</span></Button>}
          <span className="sp" />
          {graph && !gone && <span className="gzoom">
            <Button icon={<Minus aria-hidden="true" />} aria-label={t("graph.farther")} title={t("graph.farther")} onClick={() => ready?.zoom(0.5, undefined, 420)} />
            <Button icon={<Plus aria-hidden="true" />} aria-label={t("graph.nearer")} title={t("graph.nearer")} onClick={() => ready?.zoom(2, undefined, 420)} />
          </span>}
          {graph && !gone && <Button className="glistb" icon={<List aria-hidden="true" />} aria-label={t("graph.list")} aria-pressed={listed} onClick={() => setListed(!listed)}><span className="word">{t("graph.list")}</span></Button>}
          {graph && !gone && <Button icon={<Maximize aria-hidden="true" />} aria-label={t("graph.all")} title={t("graph.all")} onClick={() => ready?.all()} />}
        </div>}
        {graph && !bare && !gone && !told && <Passage graph={graph} scene={() => drawn.current} onScene={passage} />}
        {held && graph && !bare && (listed || gone) && !told && <Listed held={held} kinds={kinds} open={open} who={who} pick={(by) => go({ who: by ?? undefined, room: undefined })} {...(!gone && { close: () => setListed(false) })} />}
        {reading && <Opened held={held!} knot={reading} known={just.current === reading.row.id} stands={!!graph} open={open} {...(!gone && { tell: (k: Knot) => go({ tell: k.row.id }) })} close={() => open(null)} />}
        {told && ready && <Telling key={told.row.id} held={held!} scene={ready} knot={told} {...(next && next !== told && { another: () => go({ tell: next.row.id }) })} close={leave} />}
      </div>
    </section>
  );
}

/** Until the first of it is there: that it is on its way, and how much of it came. */
function Coming() {
  const many = coming.use();
  return <p className="gcoming"><Spinner aria-hidden="true" role={undefined} aria-label={undefined} /> <span role="status">{t("graph.coming")}</span> <span className="mono" aria-hidden="true">{many > 0 && number().format(many)}</span></p>;
}

/** What each part of the page wants done whenever the picture was drawn, one for each part. */
type Places = Map<string, NonNullable<Place>>;
const keep = (places: Places, name: string, p: Place) => void (p ? places.set(name, p) : places.delete(name));

/** Where the words of each row that is read begin or end on the page, for its thread to go to. */
function pinsIn(root: HTMLElement, graph: Graph): Map<Knot, [number, number]> {
  const box = root.getBoundingClientRect(), pins = new Map<Knot, [number, number]>();
  for (const el of root.querySelectorAll<HTMLElement>("[data-pin]")) {
    const k = graph.of(el.dataset.pin!), at = el.getBoundingClientRect();
    if (k && !pins.has(k) && (at.width || at.height)) pins.set(k, [at.left + at.width / 2 - box.left, at.top + at.height / 2 - box.top]);
  }
  return pins;
}

/** How little room a row that is read needs beside one another, and how little the buttons over the picture need beside the list, in px. */
const TWO_COLUMNS = 560, BUTTONS = 420, ALL_BUTTONS = 600;

/** What lies over the picture, so the eye looks past it. */
function roomIn(root: HTMLElement): Room & { read: number; free: number } {
  const box = root.getBoundingClientRect();
  const over = (name: string) => { const el = document.querySelector(name); return el && getComputedStyle(el).position === "sticky" && getComputedStyle(el).visibility !== "hidden" ? el.getBoundingClientRect() : null; };
  const wide = box.width > 759, list = wide ? root.querySelector(".glist")?.getBoundingClientRect() : null;
  const rail = Math.max(0, (over(".rail")?.right ?? box.left) - box.left), left = list ? Math.max(0, list.right - box.left) : rail;
  const right = Math.max(0, box.right - (over(".convo")?.left ?? box.right));
  // The key to the picture takes two rows on a phone.
  return { left, right, top: wide ? 76 : 186, bottom: wide ? 74 : 210, read: box.width - rail - right, free: box.width - left - right };
}

/** Marks where the page is too narrow to lay things side by side, which only the room that is free can tell, and says where the picture has its room. */
function fitted(root: HTMLElement): Room {
  const { read, free, ...room } = roomIn(root);
  root.toggleAttribute("data-slim", read < TWO_COLUMNS);
  root.toggleAttribute("data-tight", free < BUTTONS);
  root.toggleAttribute("data-snug", free < ALL_BUTTONS);
  // The kinds take a second line where there is little room, and the words above them make way.
  root.style.setProperty("--legend", `${root.querySelector<HTMLElement>(":scope > .legend")?.offsetHeight || 32}px`);
  return room;
}
