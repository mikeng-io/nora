import { useEffect, useRef } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { useDark } from "../shell/dark";
import { DRIFT, onStill, still } from "../thread/pace";
import { BANDS, levelsAt } from "./levels";

const N = BANDS.length;
/** The angle seeds are set at in a flower, which fills it evenly. */
const TURN = Math.PI * (3 - Math.sqrt(5));
/** A number from 0 to 1 that looks like chance and is the same each time. */
const chance = (i: number) => { const v = Math.sin(i * 127.1) * 43_758.5453; return v - Math.floor(v); };

/** Pollen about her clasp. Each grain hears one band: low notes push those near her, high ones shake the rim. */
type Grains = { count: number; angle: Float32Array; home: Float32Array; off: Float32Array; speed: Float32Array; loose: Float32Array };

function scatter(count: number): Grains {
  const g: Grains = { count, angle: new Float32Array(count), home: new Float32Array(count), off: new Float32Array(count), speed: new Float32Array(count), loose: new Float32Array(count) };
  for (let i = 0; i < count; i++) {
    // Blown a little out of place, so they lie as pollen does and not in rows.
    g.angle[i] = i * TURN + (chance(i) - 0.5) * 0.24;
    g.home[i] = Math.min(0.999, Math.max(0, Math.sqrt((i + 0.5) / count) + (chance(i + 0.3) - 0.5) * 0.12));
    g.loose[i] = 0.45 + 1.1 * chance(i + 0.7);
  }
  return g;
}

/** Nora's clasp, with her thread and what scatters from it moving to the song. `heard` says what is playing and where it is, or null while nothing sounds. */
export function Dance({ heard }: { heard: () => { levels: Uint8Array; at: number } | null }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const clasp = useRef<HTMLImageElement>(null);
  const listen = useRef(heard);
  listen.current = heard;
  const dark = useDark();
  const wake = useRef(() => {});

  useEffect(() => {
    const el = canvas.current!;
    const pen = el.getContext("2d");
    if (!pen) return;
    const band = new Float32Array(N), was = new Float32Array(N), beat = new Float32Array(N);
    let grains = scatter(0), size = 0, ratio = 1, frame = 0, last = 0, turned = 0.3, swell = 0, seen = true;

    const fit = () => {
      size = el.clientWidth;
      ratio = Math.min(devicePixelRatio, 2);
      el.width = el.height = Math.round(size * ratio);
      const count = size > 420 ? 1500 : 950;
      if (grains.count !== count) grains = scatter(count);
      ask();
    };
    const draw = (t: number) => {
      frame = 0;
      const held = still();
      const now = held ? null : listen.current();
      if (now) levelsAt(now.levels, now.at, band);
      else band.fill(0);
      const quiet = !now && swell < 0.01;
      if (!held && quiet && last && t - last < DRIFT) return ask();
      const dt = Math.min(t - (last || t - 16), 48) / 1000;
      last = t;
      let loud = 0;
      for (let b = 0; b < N; b++) {
        // A note is felt where it begins, not for as long as it is held.
        beat[b] = Math.max(0, band[b]! - was[b]!) / Math.max(dt, 0.008);
        was[b] = band[b]!;
        loud += band[b]! / N;
      }
      swell += (Math.max(band[0]!, band[1]!) - swell) * (1 - Math.exp(-dt * 16));
      turned += dt * (0.05 + loud * 0.45);
      if (clasp.current) clasp.current.style.transform = `scale(${1 + swell * 0.2}) rotate(${Math.sin(turned) * 5}deg)`;

      const style = getComputedStyle(el);
      const petal = style.color, copper = style.getPropertyValue("--copper");
      const half = (size * ratio) / 2;
      pen.setTransform(half, 0, 0, half, half, half);
      pen.clearRect(-1, -1, 2, 2);

      // Her thread, plucked by every band at once: each bends it in its own number of waves.
      pen.strokeStyle = petal;
      pen.lineWidth = 1.8 / size;
      for (let k = 0; k < 11; k++) {
        pen.globalAlpha = 0.2 + 0.35 * Math.sin((k / 11) * 3.14);
        pen.beginPath();
        for (let j = 0; j <= 120; j++) {
          const a = (j / 120) * 6.2832;
          let r = 0.27 + swell * 0.05 + 0.03 * Math.cos(5 * (a - turned) + k * 0.24);
          for (let b = 1; b < N; b++) r += band[b]! * 0.016 * Math.sin((b * 2 + 1) * a + turned * (b + 3) * 2 + k * 0.34);
          pen.lineTo(Math.cos(a) * r, Math.sin(a) * r);
        }
        pen.stroke();
      }

      const { count, angle, home, off, speed, loose } = grains;
      for (let copperish = 0; copperish < 2; copperish++) {
        pen.fillStyle = copperish ? copper : petal;
        for (let i = 0; i < count; i++) {
          if ((i % 9 === 4) !== !!copperish) continue;
          const u = home[i]!, b = Math.min(N - 1, Math.floor(u * N)), l = loose[i]!;
          if (!held) {
            speed[i]! += (beat[b]! * (0.62 - 0.36 * u) * l - 74 * l * (off[i]! - band[b]! * 0.09) - 7.5 * speed[i]!) * dt;
            off[i]! += speed[i]! * dt;
          }
          const a = angle[i]! + turned * (1.15 - u * 0.5);
          // Five petals, as on the clasp.
          const r = (0.36 + 0.42 * u) * (1 + 0.1 * Math.cos(5 * (a - turned))) + off[i]!;
          const lit = band[b]!, s = ((1.1 + 2.1 * lit * l) * (size > 420 ? 1.25 : 1)) / size;
          // What is flung far thins out before it meets the edge.
          pen.globalAlpha = Math.max(0, Math.min(1, (0.28 + 0.4 * (1 - u) + 0.6 * lit) * Math.min(1, (1 - r) * 7)));
          pen.beginPath();
          pen.arc(Math.cos(a) * r, Math.sin(a) * r, s, 0, 6.2832);
          pen.fill();
        }
      }
      if (!held) ask();
      else last = 0;
    };
    const ask = () => { if (!frame && seen && !document.hidden) frame = requestAnimationFrame(draw); };
    const view = new IntersectionObserver(([e]) => { seen = !!e?.isIntersecting; ask(); });
    const wide = new ResizeObserver(fit);
    view.observe(el);
    wide.observe(el);
    const off = onStill(ask);
    document.addEventListener("visibilitychange", ask);
    wake.current = ask;
    return () => {
      cancelAnimationFrame(frame);
      view.disconnect();
      wide.disconnect();
      off();
      document.removeEventListener("visibilitychange", ask);
    };
  }, []);
  useEffect(() => wake.current(), [dark]);
  return (
    <div className="dance" aria-hidden="true">
      <canvas ref={canvas} />
      <img ref={clasp} src={emblem} alt="" />
    </div>
  );
}
