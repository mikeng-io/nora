import type { CSSProperties } from "react";
import { t } from "../i18n";

type Point = [x: number, y: number];
const WIDE = 900, HIGH = 640;
/** A point over the cloth: how recent it is, whose strip it stands on and how high, as it is seen from the front. */
const at = (recent: number, strip: number, high = 0): Point => {
  const near = 1 / (1 + 1.5 * (1 - recent));
  return [400 + strip * 330 * near + (1 - near) * 470, 590 - (1 - near) * 500 - high * near];
};
const n = ([x, y]: Point) => `${x.toFixed(1)} ${y.toFixed(1)}`;
const stitch = (recent: number, strip: number) => `M${n(at(recent, strip))}L${n(at(recent + 0.03, strip))}`;
/** A thread that rises steeply and leans over to where it is tied. */
const rises = (from: Point, to: Point) => `M${n(from)}C${n([from[0], from[1] - (from[1] - to[1]) * 0.7])} ${n([to[0] - (to[0] - from[0]) * 0.3, to[1] + (from[1] - to[1]) * 0.12])} ${n(to)}`;

const STRIPS = [-0.9, -0.6, -0.3, 0, 0.3, 0.6, 0.9];
const GROUND = STRIPS.map((strip, i) => Array.from({ length: 15 }, (_, k) => stitch(0.02 + (k + (i % 2) / 2) * 0.064, strip)).join("")).join("");
const BELIEFS: { tied: Point; said: [number, number][] }[] = [
  { tied: at(0.72, -0.5, 210), said: [[0.882, -0.6], [0.786, -0.3], [0.69, -0.6]] },
  { tied: at(0.55, 0.06, 260), said: [[0.722, 0], [0.594, 0], [0.562, -0.3]] },
  { tied: at(0.5, 0.62, 230), said: [[0.69, 0.6], [0.562, 0.9], [0.466, 0.3]] },
];
const MEANT = at(0.68, 0.1, 500), DUE = at(1, -0.86, 190);
/** Beside which point its words stand, in parts of the drawing. */
const by = ([x, y]: Point, right = 0, down = 0): CSSProperties => ({ left: `${((x + right) / WIDE) * 100}%`, top: `${((y + down) / HIGH) * 100}%` });

/** How the cloth is read, before there is any: a few stitches, what rises from them, and what is still to come. */
export const Pattern = ({ waits }: { /** While what will take its place is still read. */ waits?: boolean }) => (
  <div className="pattern" data-waits={waits || undefined}>
    <div>
      <svg viewBox={`0 0 ${WIDE} ${HIGH}`} aria-hidden="true">
        <path className="cloth-under" d={`M${n(at(1.04, -1.08))}L${n(at(1.04, 1.08))}L${n(at(0, 1.08))}L${n(at(0, -1.08))}Z`} />
        <path className="stitches" d={GROUND} />
        <path className="lit" d={BELIEFS.flatMap(({ said }) => said.map(([recent, strip]) => stitch(recent, strip))).join("")} />
        {BELIEFS.map(({ tied, said }) => said.map(([recent, strip]) => <path key={`${recent}${strip}`} className="rising" pathLength="1" d={rises(at(recent + 0.015, strip), tied)} />))}
        {BELIEFS.map(({ tied }) => <path key={n(tied)} className="rising upper" pathLength="1" d={rises(tied, MEANT)} />)}
        <path className="spun" pathLength="1" d={`M${n(MEANT)}C${n([MEANT[0] - 130, MEANT[1] - 96])} ${n([DUE[0] - 30, MEANT[1] + 30])} ${n(DUE)}`} />
        {BELIEFS.map(({ tied: [x, y] }) => <circle key={x} className="tied" cx={x} cy={y} r="9" />)}
        <circle className="meant" cx={MEANT[0]} cy={MEANT[1]} r="12" /><circle className="tied" cx={MEANT[0]} cy={MEANT[1]} r="4" />
        <circle className="due" cx={DUE[0]} cy={DUE[1]} r="6" />
      </svg>
      <span style={by(at(1.04, 0.1), 0, 8)}>{t("graph.kind.item")}</span>
      <span style={by(BELIEFS[2]!.tied, 20, -14)}>{t("graph.kind.claim")}</span>
      <span style={by(MEANT, 24, -14)}>{t("graph.kind.intention")}</span>
      <span className="inair" style={by(DUE, -8, 14)}>{t("graph.kind.open")}</span>
    </div>
  </div>
);
