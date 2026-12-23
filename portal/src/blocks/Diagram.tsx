import { useEffect, useId, useRef, useState } from "react";
import { t } from "../i18n";
import { isDark, onPaper, useDark } from "../shell/dark";
import { night } from "../shell/theme";
import { MERMAID_PLAIN } from "../../../app/src/lib/documents/catalog";
import type { Props } from "./blocks";
import { Near } from "./shared";

const SVG = "http://www.w3.org/2000/svg";
const DRAWS = new Set([
  "svg", "g", "defs", "symbol", "use", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "textPath",
  "title", "desc", "style", "marker", "clipPath", "mask", "pattern", "linearGradient", "radialGradient", "stop",
  "filter", "feDropShadow", "feGaussianBlur", "feOffset", "feFlood", "feComposite", "feMerge", "feMergeNode", "feBlend", "feColorMatrix",
]);

/** What could fetch something, in a style or an attribute. An escape could spell any of it out of sight, so none is let in. */
const LOADS = /url\(\s*(?!["']?#)|image(-set)?\(|@import|javascript:|\\/i;

/** The drawing if it only draws, else null: nothing that loads, links or runs is put on the page, whatever
    the source did to the library's settings. The catalogue refuses such sources first. It is judged as the
    browser will read it, after the source's own spellings of a letter are gone. */
export function passive(source: string): Element | null {
  const root = new DOMParser().parseFromString(source, "image/svg+xml").documentElement;
  const all = [root, ...root.querySelectorAll("*")];
  const drawn = all.every((el) => el.namespaceURI === SVG && DRAWS.has(el.localName) && !(el.localName === "style" && LOADS.test(el.textContent!)) && [...el.attributes].every(
    ({ name, value }) => !/^on/i.test(name) && !LOADS.test(value) && (!/^(xlink:)?href$/i.test(name) || value.startsWith("#")),
  ));
  return drawn ? root : null;
}

/** A colour of the page in the theme that is drawn for, which on paper is not the page's own. */
export const token = (name: string) => {
  const probe = Object.assign(document.createElement("i"), { hidden: true });
  // Before it is on the page: the glass watches that for a change of theme.
  probe.dataset.theme = isDark() ? "dark" : "light";
  probe.style.color = `var(${name})`;
  document.body.append(probe);
  const [r, g, b] = getComputedStyle(probe).color.match(/[\d.]+/g)!.map(Number) as [number, number, number];
  probe.remove();
  return `#${[r, g, b].map((v) => Math.round(v).toString(16).padStart(2, "0")).join("")}`;
};

async function draw(id: string, source: string): Promise<Element> {
  // It draws in the live page, so a source that could make a request is refused before it is drawn.
  if (!MERMAID_PLAIN.test(source)) throw new Error("not a plain diagram");
  const { default: mermaid } = await import("mermaid");
  const [paper, wash, ink, edge, soft] = ["--raised", "--p4", "--ink", "--p8", "--p11"].map(token);
  mermaid.initialize({
    startOnLoad: false, securityLevel: "strict", suppressErrorRendering: true, maxEdges: 100, htmlLabels: false,
    flowchart: { htmlLabels: false }, fontFamily: "Inter Variable, Noto Sans HK Variable, sans-serif", theme: "base", themeCSS: ".edgeLabel rect { opacity: 1 !important; } .node rect { rx: 10px; ry: 10px; } .node :is(rect, polygon, circle, path) { filter: none !important; }",
    themeVariables: {
      background: paper, primaryColor: wash, primaryTextColor: ink, primaryBorderColor: edge, lineColor: soft,
      edgeLabelBackground: paper, secondaryColor: paper, tertiaryColor: paper, noteBkgColor: wash, noteTextColor: ink,
    },
  });
  try {
    const safe = passive((await mermaid.render(id, source)).svg);
    if (!safe) throw new Error("not a passive drawing");
    return safe;
  } finally {
    document.getElementById(`d${id}`)?.remove();
  }
}

let runs = 0;

export const Diagram = ({ props: { source, caption } }: { props: Props<"Diagram"> }) => (
  <figure className="bk-diagram"><Near high={220}><Drawing key={source} source={source} caption={caption} /></Near><figcaption dir="auto">{caption}</figcaption></figure>
);

function Drawing({ source, caption }: Props<"Diagram">) {
  const id = `m${useId().replace(/\W/g, "")}`;
  const dark = useDark(), which = night.use();
  const paper = onPaper.use();
  /** Whether the one on the page was drawn for the dark; it stays until another is there. */
  const [drawn, setDrawn] = useState<boolean | null>(null);
  const [failed, setFailed] = useState(false);
  const frame = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let gone = false;
    setFailed(false);
    draw(`${id}r${++runs}`, source).then((drawing) => {
      const el = frame.current;
      if (gone || !el) return;
      // It shrinks to fit until its words would be too small, then scrolls; on paper it only shrinks.
      const width = Number(drawing.getAttribute("viewBox")?.split(" ")[2] ?? 0);
      drawing.setAttribute("style", `display: block; margin: 0 auto; max-width: ${width}px; min-width: var(--least, ${width * 0.62}px)`);
      // In a tree of its own, so its styles reach nothing else on the page.
      (el.shadowRoot ?? el.attachShadow({ mode: "open" })).replaceChildren(document.importNode(drawing, true));
      setDrawn(dark);
    }).catch(() => gone || setFailed(true));
    return () => { gone = true; };
  }, [id, source, dark, which]);
  // Paper that is not waited for gets what the diagram says, as does whoever cannot have it drawn.
  const words = drawn === null && (failed || paper);
  return (
    <>
      {words && <div className={failed ? undefined : "late"}><p className="soft">{t(failed ? "block.noDiagram" : "block.lateDiagram")}</p><pre tabIndex={0} dir="auto">{source}</pre></div>}
      <div className="bk-drawn" role="img" aria-label={caption} tabIndex={0} hidden={words} ref={frame} data-drawing={(!failed && drawn !== dark) || undefined} data-dark={drawn || undefined} />
    </>
  );
}
