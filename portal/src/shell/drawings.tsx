// What stands on an empty page, drawn with the portal's own thread. Each is still once it is drawn.
import type { ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";

type Point = readonly [x: number, y: number];
const line = (points: Point[]) => `M${points.map(([x, y]) => `${x.toFixed(1)} ${y.toFixed(1)}`).join("L")}`;
const steps = <T,>(n: number, at: (u: number) => T) => Array.from({ length: n + 1 }, (_, i) => at(i / n));

/** Words written with one thread, along a row and back along the next. A number is how high a letter's loop stands; nothing is the space between two words. */
function script(left: number, right: number, top: number, gap: number, rows: number[][]): Point[] {
  return rows.flatMap((letters, row) => {
    const way = row % 2 ? -1 : 1, y = top + row * gap, from = way > 0 ? left : right, wide = 17, end = from + way * letters.length * wide;
    const said = letters.flatMap((high, i) => steps(20, (u): Point => {
      const turn = u * 2 * Math.PI;
      return [from + way * (i + u) * wide - way * Math.sin(turn) * high * 0.62, y - ((1 - Math.cos(turn)) / 2) * high * 2];
    }));
    const edge = way > 0 ? right : left;
    const turned = row < rows.length - 1 ? steps(16, (u): Point => [edge + (end - edge) * (1 - Math.min(1, u * 4)) * 0.5 + way * Math.sin(u * Math.PI) * gap * 0.55, y + (gap * (1 - Math.cos(u * Math.PI))) / 2]) : [];
    return [...said, ...turned];
  });
}

/** Where the ribbon behind the page begins. */
const Tie = ({ x, y }: { x: number; y: number }) => <circle className="tie" cx={x} cy={y} r="6" />;

const WRITTEN = line(script(134, 270, 150, 39, [[8, 0, 7, 13, 7, 0, 0, 8], [7, 7, 0, 12, 7, 7, 0, 7], [13, 7, 7, 0, 7, 12, 0, 0], [0, 7, 0, 7, 7, 13, 0, 7], [7, 12, 7, 0, 7]]));

/** Two sheets, and the thread writing on the upper one. */
const documents = (
  <svg viewBox="0 0 420 380" aria-hidden="true">
    <rect className="leafdrawn" x="152" y="36" width="216" height="300" rx="14" transform="rotate(8 260 186)" />
    <g transform="rotate(-4 205 196)">
      <rect className="leafdrawn" x="94" y="42" width="222" height="300" rx="14" />
      <path className="bar" d="M126,82h96" />
      <path className="spun" pathLength="1" d={`M374,118C330,92 290,96 262,112S184,116 156,118 104,134 134,150L${WRITTEN.slice(1)}c14,8 26,2 30,-8`} />
    </g>
    <Tie x={368} y={106} />
  </svg>
);

/** What she made, tied up in thread. */
const files = (
  <svg viewBox="0 0 420 380" aria-hidden="true">
    <g transform="rotate(-3 210 216)">
      <rect className="leafdrawn" x="86" y="118" width="248" height="196" rx="12" />
      <path className="fold" d="M86,168h248" />
      <path className="spun" pathLength="1" d="M181,118v196" /><path className="spun" pathLength="1" d="M188,118v196" /><path className="spun" pathLength="1" d="M86,226h248" /><path className="spun" pathLength="1" d="M86,233h248" />
      <path className="spun" pathLength="1" d="M184,118C150,60 92,58 98,92 102,116 150,122 184,118 218,122 268,112 270,86 272,54 214,62 184,118 172,140 160,152 138,156M184,118C200,146 232,150 262,142 300,132 322,118 356,126" />
      <circle className="knot" cx="184" cy="119" r="9" />
    </g>
    <Tie x={358} y={118} />
  </svg>
);

/** The thread itself: the first knot on it, and the words hang beside it. */
const threads = <div className="firstthread" aria-hidden="true"><i /><i className="tie" /></div>;

const HUES = [292, 78, 240];
/** A room: Nora and the people in it, and somebody's thread on its way in. */
const rooms = (
  <svg viewBox="0 0 420 380" aria-hidden="true">
    <path className="roomwall" d="M302,142C282,82 226,52 168,62 96,74 52,138 62,208 72,282 140,330 212,318 262,310 298,276 308,232" />
    <path className="roomwall thin" d="M294,146C274,94 222,64 170,72 104,82 62,142 71,206 80,274 144,320 210,309 256,301 288,270 299,230" />
    <image href={emblem} x="150" y="110" width="76" height="76" />
    {([[118, 226], [186, 262], [252, 216]] as const).map(([x, y], i) => <circle key={x} cx={x} cy={y} r="15" style={{ fill: `oklch(var(--hue-face) ${HUES[i]})` }} />)}
    <path className="spun" pathLength="1" d="M384,118C350,104 330,124 338,150 346,176 372,160 358,144 344,130 318,158 310,186" />
    <circle className="knot" cx="309" cy="188" r="8" />
    <Tie x={384} y={118} />
  </svg>
);

/** Two pictures hung on the thread, hills on the one in front. */
const pictures = (
  <svg viewBox="0 0 420 380" aria-hidden="true">
    <path className="spun" pathLength="1" d="M34,86C120,120 280,122 384,72" />
    <g transform="rotate(9 280 206)">
      <rect className="leafdrawn" x="204" y="112" width="156" height="194" rx="12" />
    </g>
    <g transform="rotate(-5 160 218)">
      <rect className="leafdrawn" x="70" y="110" width="184" height="226" rx="12" />
      <path className="fold" d="M88,128h148v148h-148z" />
      <path className="spun" pathLength="1" d="M88,246C112,232 122,190 142,190S168,232 184,226 206,200 236,214" />
      <circle className="knot" cx="204" cy="164" r="12" />
    </g>
    <Tie x={384} y={72} />
  </svg>
);

/** On You there are three kinds of what she believes, so the page draws them itself. */
export const DRAWN = { threads, documents, files, rooms, pictures, you: null } satisfies Record<string, ReactNode>;
export type Drawing = keyof typeof DRAWN;

/** One thread that lies along the ground and stands up as the mark of a place. */
export const Pin = () => (
  <svg className="pinned" viewBox="0 0 150 64" fill="none" aria-hidden="true">
    <path d="M2,58C24,50 44,62 62,58 70,56 74,54 75,58 66,44 56,36 56,24 56,12 64,4 75,4S94,12 94,24C94,36 84,44 75,58 78,54 86,58 96,58 114,58 128,50 148,56" /><circle cx="75" cy="24" r="6" />
  </svg>
);

/** Two bubbles of one thread: what is said to her, and what she says. */
export const Talked = () => (
  <svg className="talked" viewBox="0 0 220 128" fill="none" aria-hidden="true">
    <path className="yours" d="M132,60H116C101,60 90,49 90,34 90,18 101,6 117,6H180C196,6 207,18 207,33 207,41 204,47 200,51 200,58 204,63 212,65 202,67 194,65 188,59" />
    <path className="hers" d="M132,60C142,66 146,76 145,88 144,103 133,114 118,114H41C38,114 35,114 32,113 26,119 18,121 8,120 16,118 20,113 20,106 15,101 13,95 13,88 13,72 24,60 40,60H132" />
  </svg>
);
