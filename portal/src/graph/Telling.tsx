import { ChevronLeft, ChevronRight, Pause, Play, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { t } from "../i18n";
import { Avatar } from "../shell/people";
import { still } from "../thread/pace";
import { beyond } from "../threads/called";
import { clock } from "../time";
import type { Held } from "./holdings";
import type { Knot } from "./model";
import type { Scene } from "./scene";
import { aimOf, DEEP, linesAmong, storyOf, type Beat } from "./story";
import { noted, quoted, useRowWords, Words, wordsOf } from "./words";

const GOES = 1_900;
/** Long enough to read it aloud. */
const reads = (words: string) => 2_100 + words.length * 58;
/** What a note says now, told below its name. */
const alsoOf = (k: Knot) => (noted(k.row) && k.row.text ? beyond(k.row, wordsOf(k))[0] : null);
/** More than this is set smaller, or it runs off the page. */
const long = (words: string) => words.length > 160 || undefined;
/** What is still to come is shown where it comes down. */
const spotOf = ({ knot: k, says }: Beat) => (k.end !== null && (says === "graph.tells.next" || says === "graph.tells.then") ? { t: k.end, y: 0.03, z: k.z } : { t: k.t, y: k.y, z: k.z });

/** How one thing came about, told a row at a time: the eye goes along the threads and the words stand still. */
export function Telling({ held, scene, knot, another, close }: { held: Held; scene: Scene; knot: Knot; /** Missing when there is nothing else to tell. */ another?: () => void; close: () => void }) {
  /** Whether all it came from is there, however old. Only then is it settled what is told. */
  const [there, setThere] = useState(false);
  const [beats, setBeats] = useState<Beat[]>([]);
  const graph = held.graph.use(), came = held.came.use();
  // A row of it that may not be seen any more, or turned out to have no words, is not told either. Otherwise it stays the same story, whatever else is read.
  useEffect(() => {
    if (!there) return;
    const next = storyOf(knot);
    setBeats((was) => (next.length === was.length && next.every((b, i) => b.knot === was[i]!.knot && b.says === was[i]!.says) ? was : next));
  }, [knot, there, graph, came]);
  // It waits at its first step until every word of it was read, and never later on.
  const ready = beats.length > 0 && beats.every((b) => b.knot.read);
  const [at, setAt] = useState(0);
  const [playing, setPlaying] = useState(() => !still());
  const words = useRowWords();
  const box = useRef<HTMLDivElement>(null);
  const says = useId();
  const beat = beats[at];

  useEffect(() => {
    let left = false;
    void (async () => { await held.follow(knot, 1); await held.follow(aimOf(knot), DEEP); })().catch(() => {}).then(() => { if (!left) setThere(true); });
    return () => { left = true; };
  }, [held, knot]);
  useEffect(() => held.say(beats.map((b) => b.knot)), [held, beats]);
  // Escape leaves it from wherever the keyboard has got to.
  useEffect(() => {
    const out = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.defaultPrevented) close(); };
    document.addEventListener("keydown", out);
    return () => document.removeEventListener("keydown", out);
  }, [close]);
  useEffect(() => {
    box.current?.focus({ preventScroll: true });
    document.documentElement.dataset.telling = "";
    return () => { delete document.documentElement.dataset.telling; };
  }, []);

  // A button that is used up lets go of the keyboard, and the next word would go nowhere.
  useEffect(() => { if (!box.current?.querySelector(":focus:not(:disabled)")) box.current?.focus({ preventScroll: true }); }, [at]);

  useEffect(() => {
    if (!beats.length) return;
    const show = () => {
      const [width, height] = scene.size;
      const told = new Set<Knot>(beats.slice(0, at + 1).map((b) => b.knot));
      const { links, between } = linesAmong(told);
      const knots = new Map<Knot, number>([...between.map((k) => [k, 1.4] as const), ...[...told].map((k) => [k, k === beat?.knot ? 3.4 : 2.2] as const)]);
      scene.light({ knots, links, veil: beat ? 0.3 : 0.42, drawn: GOES });
      if (!beat) return scene.all(2_600);
      const spot = spotOf(beat), before = at ? spotOf(beats[at - 1]!) : null;
      const apart = before ? Math.abs(spot.t - before.t) : 1;
      const slim = width < 700;
      const day = Math.min(900, Math.max(26, ((slim ? 0.42 : 0.3) * width) / Math.max(0.02, apart)));
      const to = scene.at(spot, width * (slim ? 0.62 : 0.6), height * (slim ? 0.36 : 0.4), { day, high: height * 0.95, deep: (slim ? 54 : 92) * scene.thin, yaw: 0.6, tilt: 0.3, far: 1_150 });
      const now = held.graph.get().present, then = beat.knot.row.state === "open" ? now : Math.min(now, Math.max(...beats.slice(0, at + 1).map((b) => b.knot.t)) + 0.004);
      scene.look(to, at ? GOES : 2_400, before && apart * day > width * 0.5 ? 0.45 : 0.12);
      scene.run(at ? scene.moment : then, then, GOES, false);
    };
    show();
    // The page around it gives way a moment later, and then there is more room.
    const sized = () => show();
    addEventListener("resize", sized);
    return () => removeEventListener("resize", sized);
  }, [held, scene, beats, at, beat]);

  useEffect(() => {
    if (!playing || !beat || !ready) return;
    const timer = setTimeout(() => setAt(at + 1), GOES * 0.6 + reads(wordsOf(beat.knot) + (alsoOf(beat.knot) ?? "")));
    return () => clearTimeout(timer);
  }, [playing, beat, at, ready]);

  const go = (to: number) => { if (ready) setAt(Math.min(beats.length, Math.max(0, to))); };
  const keys = (e: React.KeyboardEvent) => {
    const did = { ArrowRight: () => go(at + 1), ArrowLeft: () => go(at - 1), Escape: close, " ": () => setPlaying(!playing) }[e.key];
    if (!did || (e.key === " " && e.target !== e.currentTarget)) return;
    e.preventDefault();
    e.stopPropagation();
    did();
  };
  const r = beat?.knot.row, who = r?.kind === "item" ? r.people.filter((p) => p.id === r.by) : [];
  const when = r && (beat.says === "graph.tells.next" || beat.says === "graph.tells.then" ? r.due_at : r.at);
  return (
    <div className="gtell" ref={box} tabIndex={-1} role="group" aria-label={t("graph.telling")} aria-describedby={says} onKeyDown={keys}>
      {beats.length > 0 && <div className="gsay" id={says} aria-live="polite" aria-atomic="true"><div key={at}>
        {r ? (
          <>
            <p className={r.state === "open" ? "gwho will-t" : "gwho"}>
              {who.map((p) => <Avatar key={p.id} person={p} />)}
              <span>{t(beat.says, { name: words.who(r, beat.says === "graph.tells.ended") })}</span>
              {when && <span className="soft">{clock(when)}</span>}
            </p>
            <p className={quoted(beat.knot) ? "gwords quoted" : "gwords"} data-long={long(wordsOf(beat.knot))}><Words k={beat.knot} /></p>
            {alsoOf(beat.knot) && <p className="soft">{alsoOf(beat.knot)}</p>}
          </>
        ) : (
          <>
            <p className="gwho">{t("graph.tells.thatIsAll")}</p>
            <p className="gwords" data-long={long(wordsOf(aimOf(knot)))}>{wordsOf(aimOf(knot))}</p>
            <div className="gacts">
              {another && <button className="b pri" onClick={another}>{t("graph.tellAnother")}</button>}
              <button className="b" onClick={() => setAt(0)}>{t("graph.tellAgain")}</button>
              <button className="b" onClick={close}>{t("graph.lookAround")}</button>
            </div>
          </>
        )}
      </div></div>}
      <div className="greel">
        <button className="ib" onClick={() => setPlaying(!playing)} aria-label={t(playing ? "circle.pause" : "graph.go")}>{playing ? <Pause className="i" aria-hidden="true" /> : <Play className="i" aria-hidden="true" />}</button>
        <button className="ib" onClick={() => go(at - 1)} disabled={!at} aria-label={t("graph.back")}><ChevronLeft className="i" aria-hidden="true" /></button>
        <ol>
          {beats.map((b, i) => (
            <li key={b.knot.row.id + b.says} className={b.knot.row.state === "open" ? "will" : undefined} data-done={i <= at || undefined}>
              <button aria-current={i === at ? "step" : undefined} aria-label={wordsOf(b.knot)} onClick={() => go(i)} />
            </li>
          ))}
        </ol>
        <button className="ib" onClick={() => go(at + 1)} disabled={!beat || !ready} aria-label={t("graph.forth")}><ChevronRight className="i" aria-hidden="true" /></button>
        <button className="ib" onClick={close} aria-label={t("graph.leaveStory")}><X className="i" aria-hidden="true" /></button>
      </div>
    </div>
  );
}
