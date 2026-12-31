// Her words as they are sewn: set in the page's own letters, white on nothing, for the cloth to
// take as thread.
/** The words of one belief: how wide its lines are, in cloth, and what they look like. */
export type Sewn = { wide: number; rows: number[]; picture: HTMLCanvasElement };
/** How many dots of the picture a length of cloth takes, and how high a letter and a line are, in cloth. */
const DOTS = 150, LETTER = 0.68;

const words = (text: string) => [...new Intl.Segmenter(undefined, { granularity: "word" }).segment(text)].map((s) => s.segment);
const signs = (word: string) => [...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(word)].map((s) => s.segment);
/** More lines than this are not sewn: the matter itself has the whole of it. */
const MOST = 8;
/** The fewest lines that a width allows, and then as even as they get. A word that is wider than a line goes on in the next. */
export function broken(brush: Pick<CanvasRenderingContext2D, "measureText">, text: string, most: number): string[] {
  const wide = (part: string) => brush.measureText(part).width, parts = words(text).flatMap((w) => (wide(w) > most ? signs(w) : w));
  const set = (width: number) => {
    const lines = [""];
    for (const word of parts) {
      // A mark never begins a line, unless there are so many that they would fill one.
      const long = wide(lines.at(-1)! + word);
      if (lines.at(-1)!.trim() && long > width && (!/^[\p{P}\s]/u.test(word) || long > most * 1.2)) lines.push("");
      lines[lines.length - 1] += lines.at(-1) ? word : word.trimStart();
    }
    return lines.map((l) => l.trim()).filter(Boolean);
  };
  const best = set(most);
  let width = most;
  while (width > most * 0.4 && set(width * 0.96).length === best.length) width *= 0.96;
  const lines = set(width);
  if (!lines.length) return [""];
  return lines.length > MOST ? [...lines.slice(0, MOST - 1), `${lines[MOST - 1]!}…`] : lines;
}

export function sew(text: string, font: string, most: number, row: number): Sewn {
  const picture = document.createElement("canvas"), brush = picture.getContext("2d")!;
  const style = `680 ${LETTER * DOTS}px ${font}`;
  brush.font = style;
  const lines = broken(brush, text, most * DOTS), rows = lines.map((l) => brush.measureText(l).width / DOTS + 0.1), wide = Math.max(...rows);
  picture.width = Math.ceil(wide * DOTS);
  picture.height = Math.ceil(rows.length * row * DOTS);
  brush.font = style;
  brush.fillStyle = "#fff";
  brush.textBaseline = "alphabetic";
  lines.forEach((l, i) => brush.fillText(l, 0.05 * DOTS, (i + 0.76) * row * DOTS));
  return { wide, rows, picture };
}
/** The letters of the words have to be here first, or others stand in for them. */
export const letters = (texts: string[], font: string) => Promise.all(texts.map((text) => document.fonts.load(`680 40px ${font}`, text))).catch(() => {});
