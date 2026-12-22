import { useEffect, useId, useRef, useState } from "react";
import { t } from "../i18n";
import { useDark } from "../shell/dark";
import { MERMAID_PLAIN, type Props } from "./catalog";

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

const token = (name: string) => {
  const probe = document.body.appendChild(Object.assign(document.createElement("i"), { hidden: true }));
  probe.style.color = `var(${name})`;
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
    flowchart: { htmlLabels: false }, fontFamily: "Inter Variable, Noto Sans HK Variable, sans-serif", theme: "base", themeCSS: ".edgeLabel rect { opacity: 1 !important; }",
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

export function Diagram({ source, caption }: Props<"Mermaid">) {
  const id = `m${useId().replace(/\W/g, "")}`;
  const dark = useDark();
  const [failed, setFailed] = useState(false);
  const frame = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let gone = false;
    draw(`${id}r${++runs}`, source).then((drawing) => {
      const el = frame.current;
      if (gone || !el) return;
      // It shrinks to fit until its words would be too small, then scrolls.
      const width = Number(drawing.getAttribute("viewBox")?.split(" ")[2] ?? 0);
      drawing.setAttribute("style", `display: block; margin: 0 auto; max-width: ${width}px; min-width: ${width * 0.68}px`);
      // In a tree of its own, so its styles reach nothing else on the page.
      (el.shadowRoot ?? el.attachShadow({ mode: "open" })).replaceChildren(document.importNode(drawing, true));
    }).catch(() => gone || setFailed(true));
    return () => { gone = true; };
  }, [id, source, dark]);
  return (
    <figure className="fig">
      {failed ? <><p className="soft">{t("document.noDiagram")}</p><pre tabIndex={0}>{source}</pre></> : <div className="wide" role="img" aria-label={caption} tabIndex={0} ref={frame} />}
      <figcaption>{caption}</figcaption>
    </figure>
  );
}
