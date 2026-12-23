import { ChevronLeft, ChevronRight, Pause, Play } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { t } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { hue } from "../shell/people";
import { hourMinute, weekdayOf } from "../time";
import { known, useReach, useWeek, type Week } from "./data";
import { advance, atTime, dateOf, instant, MINUTE, pause, play, seek, showDay, span, startOf, useInstant, view } from "./moment";
import { legAt } from "./movement";
import { knownUntil, signal } from "./signal";
import { dayWords } from "./words";

const WEEK = 7;
/** How long before somebody first moves a day begins to play. */
const BEFORE = 20 * MINUTE;

/** The map's one time: a week to choose a day from, and the day to move through or play. It is there for the days that can be asked for. */
export function TimeBar() {
  const v = view.use();
  const week = useWeek([0, v.day]), reach = useReach();
  const [past, ahead] = [reach !== null && week.day(0).part !== "unserved", week.coming !== "unserved"];
  if (!past && !ahead) return null;
  return (
    <Glaze className="time">
      <Days week={week} reach={past ? reach ?? undefined : 0} ahead={ahead} />
      {past && <div className={v.day > 0 ? "scrub shut" : "scrub"} inert={v.day > 0}>
        <div className="reel">
          <button className="ib" onClick={v.playing ? pause : () => play(firstMove(week, v.day) - BEFORE)} aria-label={t(v.playing ? "circle.pause" : "circle.play")}>
            {v.playing ? <Pause className="i" aria-hidden="true" /> : <Play className="i" aria-hidden="true" />}
          </button>
          <Reel week={week} />
        </div>
      </div>}
      {v.playing && <Player week={week} />}
    </Glaze>
  );
}

const firstMove = (week: Week, day: number) => Math.min(...week.tracks(day).flatMap((tr) => tr.legs.filter((l) => l.kind === "trip").map((l) => l.from)), atTime(day, 12 * 60));

/** Runs the replay, whether or not there is a map to show it on. */
function Player({ week }: { week: Week }) {
  const latest = useRef(week);
  latest.current = week;
  useEffect(() => {
    let last = Infinity, frame = 0;
    const moving = (ms: number) => { const { day, who } = view.get(); return latest.current.tracks(day).some((tr) => (!who || tr.person.id === who) && legAt(tr, ms)?.kind === "trip"); };
    const run = (at: number) => {
      advance(Math.min(100, Math.max(0, at - last)), moving);
      last = at;
      frame = requestAnimationFrame(run);
    };
    frame = requestAnimationFrame(run);
    return () => cancelAnimationFrame(frame);
  }, []);
  return null;
}

/** Seven days at a time: this week with what is coming, and with each press the week before it, back to the earliest day in `reach`. */
function Days({ week, reach, ahead }: { week: Week; reach: number | undefined; ahead: boolean }) {
  const { day: chosen } = view.use();
  const last = ahead ? 3 : 0, first = Math.max(reach ?? -Infinity, last - WEEK + 1);
  const oldest = Math.ceil((first - (reach ?? first)) / WEEK);
  const weekOf = (day: number) => Math.min(oldest, Math.max(0, Math.ceil((first - day) / WEEK)));
  const [back, setBack] = useState(() => weekOf(chosen));
  // A link may open a day long gone, and "now" is always in the first week.
  useEffect(() => setBack(weekOf(chosen)), [chosen, first, oldest]); // eslint-disable-line react-hooks/exhaustive-deps
  const row = useRef<HTMLDivElement>(null), pressed = useRef(false);
  const turn = (by: number) => { pressed.current = true; setBack(back + by); };
  // An arrow goes with the last week it leads to, and the keyboard is handed to the other one.
  useLayoutEffect(() => {
    if (pressed.current && !row.current!.contains(document.activeElement)) row.current!.querySelector<HTMLElement>(".ib")?.focus();
    pressed.current = false;
  }, [back]);
  // The oldest week begins with the earliest day, so that it is a whole one too.
  const start = Math.max(reach ?? first, first - back * WEEK);
  const days = Array.from({ length: last - first + 1 }, (_, i) => start + i);
  return (
    <div className="dayrow" ref={row}>
      {back < oldest && <button className="ib" aria-label={t("circle.earlier")} onClick={() => turn(1)}><ChevronLeft className="i" aria-hidden="true" /></button>}
      <div className="days" role="group" aria-label={t("circle.day")} style={{ "--n": days.length, "--gone": Math.min(days.length - 1, -start) } as React.CSSProperties}>
        {days.map((d) => (
          <button key={d} className={`day${d > 0 ? " ahead" : ""}${week.events.some((c) => c.day === d) ? " has" : ""}`} data-part={d < 0 && week.day(d).part === "unread" ? "unread" : undefined} aria-pressed={chosen === d} aria-label={d ? dayWords(startOf(d)) : t("circle.today")} onClick={() => showDay(d)}>
            <span className={back ? "wd" : undefined}>{d ? weekdayOf(startOf(d)) : t("circle.today")}</span>
            {back > 0 && ` ${Number(dateOf(d).slice(-2))}`}
          </button>
        ))}
      </div>
      {back > 0 && <button className="ib" aria-label={t("circle.later")} onClick={() => turn(-1)}><ChevronRight className="i" aria-hidden="true" /></button>}
    </div>
  );
}

function Reel({ week }: { week: Week }) {
  const v = view.use();
  const ms = useInstant();
  signal.use();
  const range = useRef<HTMLInputElement>(null);
  const [from, to] = span(Math.min(0, v.day));
  useEffect(() => {
    if (range.current) range.current.value = String(v.live ? to : instant());
  }, [ms, v, to]);
  const at = (t: number) => `${(Math.min(1, Math.max(0, (t - from) / (to - from))) * 100).toFixed(2)}%`;
  return (
    <div className="lanesw">
      <div className="lanes" aria-hidden="true">
        {week.tracks(Math.min(0, v.day)).map((tr) => (
          <div key={tr.person.id} className={v.who && v.who !== tr.person.id ? "lane dim" : "lane"} style={{ "--h": hue(tr.person.id) } as React.CSSProperties}>
            <b>{tr.person.name.slice(0, 1).toUpperCase()}</b>
            {known(tr).map((l) => (
              <i key={l.from} className={l.kind === "stay" ? "" : "t"} style={{ left: at(l.from), right: `calc(100% - ${at(Math.min(l.to, to, knownUntil(tr.person.id)))}${l.kind === "stay" ? " + 1px" : ""})` }} />
            ))}
          </div>
        ))}
      </div>
      <input
        ref={range} className="range" type="range" min={from} max={to} step={MINUTE} defaultValue={to}
        aria-label={t("circle.timeOfDay")} aria-valuetext={v.live ? t("circle.now") : hourMinute(ms)}
        onChange={(e) => seek(Number(e.target.value))}
      />
    </div>
  );
}
