import { useNavigate } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import { t } from "../i18n";
import { CityMap } from "./CityMap";
import { change, instant, seek, view, type View } from "./moment";
import { Panel } from "./Panel";
import { TimeBar } from "./TimeBar";

export type CircleSearch = { who?: string; place?: string; at?: string };

/** The view as the address holds it, so a moment can be linked to, shared and gone back to. */
const written = (v: View): CircleSearch => ({
  ...(v.who && { who: v.who }),
  ...(v.place && { place: v.place }),
  ...(!v.live && { at: new Date(instant()).toISOString().slice(0, 16) + "Z" }),
});

/** Circle opens on the city: where people are now, a day gone by, and what is coming. */
export function CirclePage({ search }: { search: CircleSearch }) {
  const navigate = useNavigate();
  const mine = useRef("");
  const key = JSON.stringify(search);
  useEffect(() => {
    if (key === mine.current) return;
    const at = search.at ? Date.parse(search.at) : NaN;
    if (Number.isNaN(at)) change({ day: 0, live: true, playing: false });
    else seek(at);
    change({ who: search.who ?? null, place: search.place ?? null, look: null });
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    let timer = 0;
    const write = () => {
      clearTimeout(timer);
      if (view.get().playing) return;
      timer = window.setTimeout(() => {
        const next = written(view.get());
        mine.current = JSON.stringify(next);
        void navigate({ to: "/circle", search: next, replace: true, resetScroll: false, viewTransition: false });
      }, 400);
    };
    const off = view.subscribe(write);
    return () => (clearTimeout(timer), off());
  }, [navigate]);
  return (
    <section className="world" aria-label={t("circle.title")}>
      <div className="deck">
        <CityMap />
        <TimeBar />
        <Panel />
      </div>
    </section>
  );
}
