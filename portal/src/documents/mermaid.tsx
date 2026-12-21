import { useEffect, useId, useState, type CSSProperties } from "react";
import { t } from "../i18n";
import { useDark } from "../shell/dark";
import { MERMAID_PLAIN, type Props } from "./catalog";

const FORBIDDEN = "script, foreignObject, image, a, iframe, object, embed, video, audio, link, meta";

/** The drawing if it is passive and self-contained, else null: nothing that loads, links or runs is put
    on the page, whatever the source did to the library's settings. The catalogue refuses such sources first. */
export function passive(svg: string): string | null {
  if (/url\(\s*(?!["']?#)|@import|javascript:/i.test(svg)) return null;
  const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
  if (doc.querySelector("parsererror") || doc.querySelector(FORBIDDEN)) return null;
  const attributes = [...doc.querySelectorAll("*")].flatMap((el) => [...el.attributes]);
  const active = attributes.some(({ name, value }) => /^on/i.test(name) || (/^(xlink:)?href$/i.test(name) && !value.startsWith("#")));
  return active ? null : svg;
}

const token = (name: string) => {
  const probe = document.body.appendChild(Object.assign(document.createElement("i"), { hidden: true }));
  probe.style.color = `var(${name})`;
  const [r, g, b] = getComputedStyle(probe).color.match(/[\d.]+/g)!.map(Number) as [number, number, number];
  probe.remove();
  return `#${[r, g, b].map((v) => Math.round(v).toString(16).padStart(2, "0")).join("")}`;
};

async function draw(id: string, source: string): Promise<string> {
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

/** How wide it was drawn. It shrinks to fit until its words would be too small, then scrolls. */
const widthOf = (svg: string) => Number(/viewBox="\S+ \S+ (\S+)/.exec(svg)?.[1] ?? 0);

let runs = 0;

export function Diagram({ source, caption }: Props<"Mermaid">) {
  const id = `m${useId().replace(/\W/g, "")}`;
  const dark = useDark();
  const [svg, setSvg] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let gone = false;
    draw(`${id}r${++runs}`, source).then((s) => gone || (setSvg(s), setFailed(false)), () => gone || setFailed(true));
    return () => { gone = true; };
  }, [id, source, dark]);
  return (
    <figure className="fig">
      {failed && <><p className="soft">{t("document.noDiagram")}</p><pre tabIndex={0}>{source}</pre></>}
      {!failed && svg && <div className="wide" role="img" aria-label={caption} tabIndex={0} style={{ "--least": `${widthOf(svg) * 0.68}px` } as CSSProperties} dangerouslySetInnerHTML={{ __html: svg }} />}
      <figcaption>{caption}</figcaption>
    </figure>
  );
}
