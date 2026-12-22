import { ChevronLeft, ChevronRight, Pause, Play, X } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { still } from "../thread/pace";
import { clock } from "../time";
import type { Knot } from "./model";
import type { Scene } from "./scene";
import { aimOf, linesAmong, storyOf, type Beat } from "./story";
import { quoted, wordsOf } from "./words";

const GOES = 1_900;
/** Long enough to read it aloud. */
const reads = (words: string) => 2_100 + words.length * 58;
/** What is still to come is shown where it comes down. */
const spotOf = ({ knot: k, says }: Beat) => (k.end !== null && (says === "graph.tells.next" || says === "graph.tells.then") ? { t: k.end, y: 0.03, z: k.z } : { t: k.t, y: k.y, z: k.z });

/** How one thing came about, told a row at a time: the eye goes along the threads and the words stand still. */
export function Telling({ scene, knot, another, close }: { scene: Scene; knot: Knot; another: () => void; close: () => void }) {
  const beats = useMemo(() => storyOf(knot), [knot]);
  const [at, setAt] = useState(0);
  const [playing, setPlaying] = useState(() => !still());
  const names = useNames();
  const box = useRef<HTMLDivElement>(null);
  const says = useId();
  const beat = beats[at];

  useEffect(() => {
    box.current?.focus({ preventScroll: true });
    document.documentElement.dataset.telling = "";
    return () => { delete document.documentElement.dataset.telling; };
  }, []);

  // A button that is used up lets go of the keyboard, and the next word would go nowhere.
  useEffect(() => { if (!box.current?.querySelector(":focus:not(:disabled)")) box.current?.focus({ preventScroll: true }); }, [at]);

  useEffect(() => {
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
      const then = beat.knot.row.state === "open" ? 0 : Math.min(0, Math.max(...beats.slice(0, at + 1).map((b) => b.knot.t)) + 0.004);
      scene.look(to, at ? GOES : 2_400, before && apart * day > width * 0.5 ? 0.45 : 0.12);
      scene.run(at ? scene.moment : then, then, GOES, false);
    };
    show();
    // The page around it gives way a moment later, and then there is more room.
    const sized = () => show();
    addEventListener("resize", sized);
    return () => removeEventListener("resize", sized);
  }, [scene, beats, at, beat]);

  useEffect(() => {
    if (!playing || !beat) return;
    const timer = setTimeout(() => setAt(at + 1), GOES * 0.6 + reads(wordsOf(beat.knot.row)));
    return () => clearTimeout(timer);
  }, [playing, beat, at]);

  const go = (to: number) => setAt(Math.min(beats.length, Math.max(0, to)));
  const keys = (e: React.KeyboardEvent) => {
    const did = { ArrowRight: () => go(at + 1), ArrowLeft: () => go(at - 1), Escape: close, " ": () => setPlaying(!playing) }[e.key];
    if (!did || (e.key === " " && e.target !== e.currentTarget)) return;
    e.preventDefault();
    e.stopPropagation();
    did();
  };
  const r = beat?.knot.row;
  const when = r && (beat.says === "graph.tells.next" || beat.says === "graph.tells.then" ? r.due_at : r.at);
  return (
    <div className="gtell" ref={box} tabIndex={-1} role="group" aria-label={t("graph.telling")} aria-describedby={says} onKeyDown={keys}>
      <div className="gsay" id={says} aria-live="polite" aria-atomic="true"><div key={at}>
        {r ? (
          <>
            <p className={r.state === "open" ? "gwho will-t" : "gwho"}>
              {r.by && r.kind === "item" && r.form === "message" && <Avatar person={r.by} />}
              <span>{t(beat.says, { name: r.by ? names([r.by]) : "" })}</span>
              {when && <span className="soft">{clock(when)}</span>}
            </p>
            <p className={quoted(r) ? "gwords quoted" : "gwords"}>{quoted(r) ? t("graph.quote", { words: r.text! }) : wordsOf(r)}</p>
          </>
        ) : (
          <>
            <p className="gwho">{t("graph.tells.thatIsAll")}</p>
            <p className="gwords">{wordsOf(aimOf(knot).row)}</p>
            <div className="gacts">
              <button className="b pri" onClick={another}>{t("graph.tellAnother")}</button>
              <button className="b" onClick={() => setAt(0)}>{t("graph.tellAgain")}</button>
              <button className="b" onClick={close}>{t("graph.lookAround")}</button>
            </div>
          </>
        )}
      </div></div>
      <div className="greel">
        <button className="ib" onClick={() => setPlaying(!playing)} aria-label={t(playing ? "circle.pause" : "graph.go")}>{playing ? <Pause className="i" aria-hidden="true" /> : <Play className="i" aria-hidden="true" />}</button>
        <button className="ib" onClick={() => go(at - 1)} disabled={!at} aria-label={t("graph.back")}><ChevronLeft className="i" aria-hidden="true" /></button>
        <ol>
          {beats.map((b, i) => (
            <li key={b.knot.row.id + b.says} className={b.knot.row.state === "open" ? "will" : undefined} data-done={i <= at || undefined}>
              <button aria-current={i === at ? "step" : undefined} aria-label={wordsOf(b.knot.row)} onClick={() => go(i)} />
            </li>
          ))}
        </ol>
        <button className="ib" onClick={() => go(at + 1)} disabled={!beat} aria-label={t("graph.forth")}><ChevronRight className="i" aria-hidden="true" /></button>
        <button className="ib" onClick={close} aria-label={t("graph.leaveStory")}><X className="i" aria-hidden="true" /></button>
      </div>
    </div>
  );
}
