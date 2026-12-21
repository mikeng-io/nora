import { useNavigate } from "@tanstack/react-router";
import { ChevronLeft, MessageCircle, TrainFront, Maximize, Utensils, Wrench, type LucideIcon } from "lucide-react";
import { createElement, useEffect, useRef, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { demo } from "../api/demo";
import { people } from "../api/sample/common";
import { askAbout } from "../conversation/state";
import { t } from "../i18n";
import { hue } from "../shell/people";
import { mountMap, type MapHandle } from "./mapEngine";
import type { Basemap } from "./basemap";

const ICONS: Record<string, LucideIcon> = {
  "train-front": TrainFront, "chevron-left": ChevronLeft, wrench: Wrench,
  utensils: Utensils, maximize: Maximize, "message-circle": MessageCircle,
};

/**
 * The engine writes its own markup, so each icon is drawn once, as the app draws it, when this
 * module loads: outside any render, where drawing synchronously is allowed.
 */
const drawn: Record<string, string> = (() => {
  const box = document.createElement("div");
  const root = createRoot(box);
  const names = Object.keys(ICONS);
  flushSync(() => root.render(names.map((n) => createElement("i", { key: n }, createElement(ICONS[n]!, { className: "i", "aria-hidden": true })))));
  const out = Object.fromEntries(names.map((n, i) => [n, box.children[i]!.innerHTML]));
  root.unmount();
  return out;
})();
const ic = (name: string) => drawn[name] ?? drawn["message-circle"]!;

/** The engine's people, keyed as the draft keyed them, in the colours they have everywhere. */
const P: Record<string, [string, number]> = {
  T: [people.theo.name, hue(people.theo.id)],
  M: [people.mei.name, hue(people.mei.id)],
  R: [people.ravi.name, hue(people.ravi.id)],
  I: [t("nav.you"), hue(people.you.id)],
};
/** The name the map shows for one of its people. */
export const mapName = (k: string) => P[k]?.[0] ?? k;
export const MAP_PERSON: Record<string, string> = { T: people.theo.id, M: people.mei.id, R: people.ravi.id, I: people.you.id };
const THREAD: Record<string, string> = { dinner: "thread-dinner", boiler: "thread-boiler", passport: "thread-passport" };

const av = (k: string) => `<span class="av" data-av="${k}" style="--h:${P[k]![1]}" title="${P[k]![0]}">${P[k]![0].slice(0, 1)}</span>`;

function swap(el: Element, html: string) {
  if (el.innerHTML === html) return;
  el.innerHTML = html;
  el.classList.remove("swap");
  void (el as HTMLElement).offsetWidth;
  el.classList.add("swap");
}

/** The streets load with their own chunk; until then the engine draws on an empty sea. */
function streetsUnder(el: HTMLElement, interactive: boolean): Basemap {
  let real: Basemap | null = null;
  let hand: Parameters<Basemap["onUser"]>[0] | null = null;
  let at: [number, number, number] | null = null;
  let gone = false;
  void import("./basemap").then(({ mountBasemap }) => {
    if (gone) return;
    real = mountBasemap(el, { interactive });
    if (hand) real.onUser(hand);
    if (at) real.view(...at);
  });
  return {
    view(x, y, k) {
      at = [x, y, k];
      real?.view(x, y, k);
    },
    onUser(cb) {
      hand = cb;
      real?.onUser(cb);
    },
    destroy() {
      gone = true;
      real?.destroy();
    },
  };
}

/** The draft's map, mounted into this page, following the sample switches. */
export function MapView({ mini = false, onHandle, children }: { mini?: boolean; onHandle?: (h: MapHandle | null) => void; children?: ReactNode }) {
  const ref = useRef<HTMLElement>(null);
  const navigate = useNavigate();
  const lost = demo.signalLost.use();
  const down = demo.locationDown.use();
  const handle = useRef<MapHandle | null>(null);

  useEffect(() => {
    const root = ref.current;
    const streets = root?.querySelector<HTMLElement>(".basemap");
    if (!root || !streets) return;
    const basemap = streetsUnder(streets, !mini);
    const h = mountMap(root, {
      ic, P, av, swap, mini, basemap,
      T: { dinner: { t: "Find a place for Wednesday's dinner" }, boiler: { t: "The boiler is repaired on Tuesday" } },
      avs: (keys) => `<span class="avs">${keys.map(av).join("")}</span>`,
      reduce: matchMedia("(prefers-reduced-motion: reduce)").matches,
      onOpen: (k) => void navigate({ to: "/threads/$id", params: { id: THREAD[k] ?? k }, viewTransition: true }),
      onAsk: (label) => askAbout({ kind: "place", id: label, label }),
    });
    handle.current = h;
    onHandle?.(h);
    return () => {
      h.destroy();
      basemap.destroy();
      handle.current = null;
      onHandle?.(null);
    };
  }, [mini, navigate, onHandle]);

  useEffect(() => handle.current?.setLost(lost), [lost]);
  useEffect(() => handle.current?.setDown(down), [down]);

  return (
    <section className="world" ref={ref} aria-label={mini ? undefined : t("circle.title")} aria-hidden={mini || undefined}>
      <div className="map" id="map">
        <div className="basemap" />
        <svg className="geo" id="geo" viewBox="0 0 1000 700" preserveAspectRatio="none" aria-hidden="true">
          <g id="roads" />
          <g id="trips" />
        </svg>
        <div id="marks" />
        <div className="mtop">
          <div className="when glass" id="when" role="status"><span>{t("circle.now")}</span></div>
          <span className="sp" />
          <button className="b glass" id="tonow" hidden>{t("circle.backToNow")}</button>
          <button className="ib glass" id="fit" aria-label={t("circle.everyone")}>
            <Maximize className="i" aria-hidden="true" />
          </button>
        </div>
      </div>
      <div className="time">
        <div>
          <div className="days" id="days" role="group" aria-label={t("circle.day")} />
          <div className="scrub" id="scrub">
            <div>
              <div className="lanes" id="lanes" aria-hidden="true" />
              <input className="range" id="range" type="range" step="1" aria-label={t("circle.timeOfDay")} />
            </div>
          </div>
        </div>
      </div>
      <div className="sheetp" id="sheetp"><div className="in" id="cpanel" />{children}</div>
    </section>
  );
}
