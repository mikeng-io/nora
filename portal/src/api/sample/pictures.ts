// The sample's pictures, drawn as cut paper laid over paper, because it has no photographs of anyone.
import type { Schemas } from "../client";

type Layer = [d: string, fill: string];
const scene = (sky: string, layers: Layer[], more = "") =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 420" width="800" height="420" preserveAspectRatio="xMidYMid slice"><rect width="800" height="420" fill="${sky}"/>${layers.map(([d, fill]) => `<path d="${d}" fill="${fill}"/>`).join("")}${more}</svg>`;
const towers = (fill: string, foot: number, all: [x: number, top: number, wide: number][]) => `<g fill="${fill}">${all.map(([x, y, w]) => `<rect x="${x}" y="${y}" width="${w}" height="${foot - y}"/>`).join("")}</g>`;
const HARBOUR: [number, number, number][] = [[40, 206, 34], [82, 168, 26], [116, 190, 40], [166, 140, 24], [198, 176, 36], [242, 204, 30], [286, 152, 30], [324, 184, 44], [376, 118, 26], [410, 170, 34], [452, 196, 40], [500, 146, 28], [536, 180, 38], [584, 206, 30], [622, 160, 28], [658, 190, 44], [712, 172, 30], [750, 202, 40]];

const DRAWN = {
  peak: () => scene("#F6E3D3", [
    ["M0 236C70 214 120 170 190 176C262 182 300 232 372 214C452 194 500 136 572 146C650 156 700 214 800 196V420H0Z", "#DCC9C0"],
    ["M0 274C60 262 128 214 214 226C300 238 340 288 420 268C508 246 560 196 640 214C712 230 752 264 800 256V420H0Z", "#A9AFC4"],
    ["M0 318C92 296 150 268 240 282C330 296 372 338 470 320C566 302 616 262 700 280C746 290 776 306 800 304V420H0Z", "#66779F"],
    ["M0 366C110 340 196 332 290 344C392 358 452 384 560 368C650 354 724 330 800 342V420H0Z", "#324575"],
  ], '<circle cx="706" cy="84" r="40" fill="#D9774A"/><path d="M36,402C150,356 214,398 300,366C378,336 396,306 452,300C512,294 520,268 566,232C588,214 580,190 604,172" fill="none" stroke="#FEFDFA" stroke-width="3" stroke-dasharray="2,9" stroke-linecap="round"/><circle cx="604" cy="170" r="6" fill="#AF5321" stroke="#FEFDFA" stroke-width="3"/>'),
  trees: () => scene("#EAEBDD", [
    ["M0 170C140 120 300 150 420 130C560 108 680 140 800 110V420H0Z", "#C9D0B4"], ["M0 250C160 210 320 240 470 220C610 202 700 224 800 206V420H0Z", "#93A37C"],
    ["M0 420V330C120 300 250 318 330 330C300 360 280 392 270 420Z", "#566B4C"], ["M800 420V300C690 286 560 306 500 334C520 366 540 392 548 420Z", "#566B4C"],
    ["M270 420C284 380 312 348 340 328C392 292 430 282 452 246C480 290 470 316 500 338C526 366 540 392 548 420Z", "#EFE2CB"],
  ]),
  ridge: () => scene("#DDE3EE", [
    ["M0 190C120 140 220 210 340 170C470 126 560 90 660 130C720 154 760 140 800 126V420H0Z", "#B7C0D8"], ["M0 262C130 214 240 270 380 232C520 194 610 176 700 206C750 222 780 216 800 210V420H0Z", "#7E8FB8"],
    ["M0 346C150 306 300 350 450 318C590 290 690 280 800 300V420H0Z", "#3F5285"],
  ], '<circle cx="180" cy="104" r="28" fill="#F2DCBE"/>'),
  harbour: () => scene("#F3D9C6", [["M0 214C160 178 300 200 420 186C560 170 660 196 800 176V300H0Z", "#C98F78"]],
    `${towers("#7C4B45", 300, HARBOUR)}<rect y="296" width="800" height="124" fill="#324575"/><g stroke="#F3D9C6" stroke-width="3" stroke-linecap="round" opacity=".55"><path d="M90 332h120M300 350h170M560 328h110M160 382h90M480 390h180"/></g>`),
  east: () => scene("#E8E6DA", [["M0,200C200,140 420,210 800,120V420H0Z", "#B9C3A4"], ["M0,300C240,230 500,300 800,210V420H0Z", "#7F926B"]], '<path d="M20,400C180,350 260,330 380,316C520,300 640,262 790,238" fill="none" stroke="#FEFDFA" stroke-width="9" stroke-linecap="round"/>'),
  stairs: () => scene("#E3E0E6", [["M0 260C160 120 300 90 420 110C560 134 660 250 800 300V420H0Z", "#A79FB4"], ["M0 360C200 280 420 260 800 380V420H0Z", "#6A6280"]], '<path d="M420 116L446 156L428 182L462 222L440 252L478 296L458 326L500 372" fill="none" stroke="#FEFDFA" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>'),
  street: () => scene("#3B3550", [["M0 0H250L330 420H0Z", "#5A3B47"], ["M800 0H560L470 420H800Z", "#6E4540"], ["M330 420L392 250H414L470 420Z", "#D9A06F"]],
    '<g fill="#F6D9A8"><circle cx="300" cy="96" r="15"/><circle cx="362" cy="120" r="13"/><circle cx="424" cy="122" r="13"/><circle cx="488" cy="98" r="15"/><rect x="60" y="230" width="90" height="70" rx="6"/><rect x="640" y="210" width="96" height="84" rx="6"/></g><path d="M250 74C330 128 470 128 556 72" fill="none" stroke="#F6D9A8" stroke-width="2"/>'),
};
export type Picture = keyof typeof DRAWN;
const ALL = Object.keys(DRAWN) as Picture[];

const LETTERS = "abcdef";
/** The code a sample picture is known by in custody. */
export const mediaOf = (name: Picture): string => { const n = ALL.indexOf(name); return `${LETTERS[n % 6]}${LETTERS[Math.floor(n / 6)]}`.repeat(6); };
/** Every sample picture, as a read names the blobs that hold them. */
export const blobs = (): Schemas["DocumentBlobRef"][] => ALL.map((name) => ({ hash: mediaOf(name).repeat(5) + "abcd", key: name }));
export const samplePicture = (key: string): string | null => (key in DRAWN ? `data:image/svg+xml,${encodeURIComponent(DRAWN[key as Picture]())}` : null);
