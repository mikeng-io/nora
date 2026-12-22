import { Pause, Play } from "lucide-react";
import { useEffect, useRef } from "react";
import { t } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { hue } from "../shell/people";
import { hourMinute, weekdayOf } from "../time";
import { known, useWeek } from "./data";
import { instant, MINUTE, pause, play, seek, showDay, span, startOf, useInstant, view } from "./moment";
import { knownUntil, signal } from "./signal";

const DAYS = [-3, -2, -1, 0, 1, 2, 3];

/** The map's one time: a week to choose a day from, and the day to move through or play. */
export function TimeBar() {
  const v = view.use();
  const week = useWeek();
  return (
    <Glaze className="time">
      <div className="days" role="group" aria-label={t("circle.day")}>
        {DAYS.map((d) => (
          <button key={d} className={`day${d > 0 ? " ahead" : ""}${week?.day(d)?.events.length ? " has" : ""}`} aria-pressed={v.day === d} aria-label={d ? weekdayOf(startOf(d), true) : t("circle.today")} onClick={() => showDay(d)}>
            {d ? weekdayOf(startOf(d)) : t("circle.today")}
          </button>
        ))}
      </div>
      <div className={v.day > 0 ? "scrub shut" : "scrub"} inert={v.day > 0}>
        <div className="reel">
          <button className="ib" onClick={v.playing ? pause : play} aria-label={t(v.playing ? "circle.pause" : "circle.play")}>
            {v.playing ? <Pause className="i" aria-hidden="true" /> : <Play className="i" aria-hidden="true" />}
          </button>
          <Reel />
        </div>
      </div>
    </Glaze>
  );
}

function Reel() {
  const v = view.use();
  const ms = useInstant();
  const week = useWeek();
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
        {week?.tracks(Math.min(0, v.day)).map((tr) => (
          <div key={tr.person.id} className={v.who && v.who !== tr.person.id ? "lane dim" : "lane"} style={{ "--h": hue(tr.person.id) } as React.CSSProperties}>
            <b>{tr.person.name.slice(0, 1).toUpperCase()}</b>
            {known(tr).map((l) => (
              <i key={l.from} className={l.kind === "stay" ? "" : l.by === "train" ? "t r" : "t"} style={{ left: at(l.from), right: `calc(100% - ${at(Math.min(l.to, to, knownUntil(tr.person.id)))}${l.kind === "stay" ? " + 1px" : ""})` }} />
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
