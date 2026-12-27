import { useEffect, useRef, useState, type RefObject } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { herself } from "./calling";
import type { Mood } from "./her/conduct";
import type { Scene } from "./her/scene";

/** Nora in a call. Where nothing may move she is one still picture for each mood, and where the browser cannot draw her she is her emblem. */
export function Her({ still, mood, seeking, foot, corner }: { still: boolean; mood: Mood; seeking: boolean; /** What lies over her below, and at the top right. */ foot: RefObject<HTMLElement | null>; corner: RefObject<HTMLElement | null> | null }) {
  const canvas = useRef<HTMLCanvasElement>(null), drawn = useRef<Scene | null>(null), [cannot, setCannot] = useState(false);
  const now = useRef({ mood, seeking, corner });
  now.current = { mood, seeking, corner };
  useEffect(() => {
    let here = true;
    const el = canvas.current;
    if (!el) return;
    void import("./her/scene").then(({ scene }) => {
      if (!here) return;
      const made = scene(el, {
        still, ground: getComputedStyle(el).backgroundColor,
        now: () => ({ mood: herself.conduct()?.mood ?? "awake", seeking: herself.conduct()?.seeking ?? false }),
        heard: herself.heard,
        covered: () => {
          const box = el.getBoundingClientRect(), under = foot.current?.getBoundingClientRect(), beside = now.current.corner?.current;
          return { top: 0, foot: under ? Math.max(0, box.bottom - Math.max(box.top, under.top)) : 0, aside: beside ? { w: beside.offsetWidth, h: beside.offsetHeight } : null };
        },
        lost: () => setCannot(true),
      });
      drawn.current = made;
      if (made) herself.conduct()?.on(made.stage); else setCannot(true);
    }).catch(() => { if (here) setCannot(true); });
    return () => { here = false; herself.conduct()?.on(null); drawn.current?.end(); drawn.current = null; };
  }, [still, foot]);
  useEffect(() => drawn.current?.again(), [mood, seeking]);
  return cannot ? <img className="callmark" src={emblem} alt="" /> : <canvas ref={canvas} aria-hidden="true" />;
}
