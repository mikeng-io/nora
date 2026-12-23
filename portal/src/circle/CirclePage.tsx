import { useNavigate } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import { t } from "../i18n";
import { CityMap } from "./CityMap";
import { change, instant, seek, useToday, view, type View } from "./moment";
import { Panel } from "./Panel";
import { TimeBar } from "./TimeBar";
import { zone } from "../zone";

export type CircleSearch = { who?: string; place?: string; event?: string; at?: string };

/** The view as the address holds it, so a moment can be linked to, shared and gone back to. */
const written = (v: View): CircleSearch => ({
  ...(v.who && { who: v.who }),
  ...(v.place && { place: v.place }),
  ...(v.event && { event: v.event }),
  ...(!v.live && { at: new Date(instant()).toISOString().slice(0, 16) + "Z" }),
});

/** Circle opens on the city: its people, what they have planned and the places they keep. */
export function CirclePage({ search }: { search: CircleSearch }) {
  const navigate = useNavigate();
  const mine = useRef("");
  const key = JSON.stringify(search);
  useEffect(() => {
    if (key === mine.current) return;
    mine.current = key;
    const at = search.at ? Date.parse(search.at) : NaN;
    if (Number.isNaN(at)) change({ day: 0, live: true, playing: false });
    else seek(at);
    change({ who: search.who ?? null, place: search.place ?? null, event: search.event ?? null, adding: null, look: null });
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  // At midnight the moment looked at stays, and is a day further back. By the clock of another zone it may be on another day, too.
  const today = useToday(), there = zone.use();
  useEffect(() => { const { live, playing } = view.get(); if (!live) seek(instant(), playing); }, [today, there]);
  useEffect(() => {
    let timer = 0;
    const write = () => {
      clearTimeout(timer);
      if (view.get().playing) return;
      timer = window.setTimeout(() => {
        const next = written(view.get());
        // What is hidden is not in the address. Going to the address one is at would fade the whole page, and the map in it.
        if (JSON.stringify(next) === mine.current) return;
        mine.current = JSON.stringify(next);
        void navigate({ to: "/circle", search: next, replace: true, resetScroll: false, viewTransition: false });
      }, 400);
    };
    const off = view.subscribe(write);
    return () => (clearTimeout(timer), off());
  }, [navigate]);
  return (
    <section className="world" aria-label={t("circle.title")}>
      <h1 className="sr">{t("circle.title")}</h1>
      <div className="deck">
        <CityMap />
        <TimeBar />
        <Panel />
      </div>
    </section>
  );
}
