import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { Film, History, List, Maximize, Minus, Plus, X } from "lucide-react";
import { Button } from "glisse";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Spinner } from "@portal/ui/spinner";
import type { Holding, HoldingKind } from "../api/holdings";
import { talk } from "../conversation/state";
import { inLanguage, t } from "../i18n";
import { useMe } from "../shell/session";
import { store } from "../shell/store";
import { ReadNotice } from "../threads/ReadNotice";
import { Card } from "./Card";
import { Going, useMatters } from "./Going";
import { breakOff, coming, FARTHEST, graphQuery, openingQuery, WINDOW } from "./holdings";
import { Labels } from "./Labels";
import { KINDS, Listed } from "./Listed";
import { Mark } from "./Mark";
import type { Graph, Knot } from "./model";
import { Only } from "./Only";
import { Opened } from "./Opened";
import { Passage } from "./Passage";
import { Pattern } from "./Pattern";
import { chaptersOf } from "./replay/chapters";
import { tellable } from "./story";
import { Telling } from "./Telling";
import { stepOnStage, useGraphScene } from "./useGraphScene";
import { useRowWords, wordsOf } from "./words";

/** It is only fetched by whoever plays it. */
const Replay = lazy(() => import("./replay/Replay").then((m) => ({ default: m.Replay })));
/** One row that is read or told, whether what is new is played, and whose rows, or of which room, are looked at alone. */
export type GraphSearch = { row?: string | undefined; tell?: string | undefined; play?: string | undefined; who?: string | undefined; room?: string | undefined };
/** Until the first read there is no graph. */
const none = store<Graph | null>(null), quiet = store(0), stands = store(false);
const number = inLanguage((l) => new Intl.NumberFormat(l));

/** What Nora holds, as cloth and thread: what happened is stitched on the ground, and threads rise from it to what she believes and means to do. */
export default function GraphPage({ search, came }: { search: GraphSearch; came: string }) {
  const root = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const stage = useRef<HTMLDivElement>(null);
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
  const navigate = useNavigate();
  /** What had the keyboard when a row or a telling was opened. It is given back when that is closed, as soon as it shows again. */
  const from = useRef<HTMLElement | null>(null);
  const { who, room } = search;
  // Without a picture nothing can be told: then it is read instead. A row beyond the picture is read alone.
  const id = search.row ?? search.tell;
  const [alone, setAlone] = useState<{ id: string; there: boolean }>();
  const asked = id ? rows?.of(id) : undefined;
  const told = search.row || gone || !graph ? undefined : asked, knot = search.row || gone ? asked : undefined;
  const plays = !!search.play && !id && !gone && !!graph;
  const away = !!asked || plays;
  const latest = useRef({ away, held });
  latest.current = { away, held };
  const go = useCallback((next: GraphSearch, instead = false) => {
    // What alone is looked at stays so through whatever is opened from it.
    const to = { ...(who && { who }), ...(room && { room }), ...next };
    if ((to.row ?? to.tell ?? to.play) && !latest.current.away) from.current = document.activeElement as HTMLElement | null;
    void navigate({ to: "/graph", search: to, replace: instead, resetScroll: false, viewTransition: false });
  }, [navigate, who, room]);
  const open = useCallback((k: Knot | null) => go(k ? { row: k.row.id } : {}), [go]);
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
  }, [held, id, asked, gone, !graph]);
  useEffect(() => () => { just.current = undefined; }, [asked]);
  const matters = useMatters();
  useEffect(() => held?.name(matters.known), [held, matters.known]);
  useEffect(() => held?.only(who ? (r: Holding) => r.by === who || r.people.some((p) => p.id === who) : room ? (r: Holding) => r.room?.id === room : null), [held, who, room]);
  const going = useMemo(() => matters.shown.filter((m) => (!who || m.people.some((p) => p.id === who)) && (!room || m.room?.id === room)), [matters.shown, who, room]);
  const talking = talk.open.use();
  const words = useRowWords();
  // A matter that is pointed at by its name is lit in the picture like one that is pointed at there.
  const [named, setNamed] = useState(false);
  /** What the keyboard goes back to, while it does not show yet. */
  const late = useRef<HTMLElement | null>(null);
  // A row that is read or told lights its own, whatever kind it is.
  const kind = told || knot ? null : hovered ?? pinned;
  const { drawn, ready, labels, passage, hovering } = useGraphScene({
    root, canvas, stage, came, graph, held, knot, told, over, setOver, setNamed, onGone: setGone, listed, talking, kind, away, open, late,
  });

  const light = useCallback((anchor: string | null) => { setNamed(!!anchor); if (!latest.current.away) setOver((anchor && latest.current.held?.graph.get().knots.find((k) => k.row.id === anchor)) || null); }, []);
  const openMatter = useCallback((anchor: string) => go({ row: anchor }), [go]);
  const stories = useMemo(() => (graph ? tellable(graph) : []), [graph]);
  const lately = useMemo(() => !!graph && chaptersOf(graph).length > 0, [graph]);
  const next = stories[(stories.findIndex((k) => k === told) + 1) % (stories.length || 1)];
  const leave = useCallback(() => go({}), [go]);
  const kinds = useMemo(() => KINDS.filter((kind) => graph?.knots.some((k) => k.row.kind === kind)), [graph]);
  const hers = kinds.length > 0 && !kinds.some((k) => k === "item" || k === "aggregate");
  // With nothing held there is nothing to look at or to move: only the title and why it is empty.
  const why = bare && !lacks && !trouble && <p role="status">{t(end ? "graph.nothing" : "graph.nothingLately")}</p>;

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

  const reading = !told && knot;
  return (
    <section className="world" aria-label={t("graph.title")}>
      <div className="deck graph" ref={root} data-state={told || plays ? "told" : reading ? "read" : "whole"} data-listed={listed || undefined} data-gone={gone || undefined} data-bare={!graph || bare || undefined} data-first={(why && end) || undefined}>
        <canvas ref={canvas} aria-hidden="true" />
        <div className="gstage" ref={stage} tabIndex={0} role="group" aria-label={t("graph.stage")} onKeyDown={(e) => stepOnStage(e, { graph, ready, knot, told, over, held, setOver, open, clearLate: () => { late.current = null; } })} />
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
          {lately && !gone && <Button variant="filled" icon={<History aria-hidden="true" />} onClick={() => go({ play: "lately" })}>{t("graph.missed")}</Button>}
          {stories[0] && !gone && <Button {...(!lately && { variant: "filled" })} icon={<Film aria-hidden="true" />} aria-label={t("graph.tell")} onClick={() => go({ tell: stories[0]!.row.id })}><span className="long">{t("graph.tell")}</span></Button>}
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
        {plays && held && <Suspense><Replay held={held} open={open} close={leave} /></Suspense>}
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
