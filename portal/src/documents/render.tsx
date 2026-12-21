import type { ReactNode } from "react";
import { t } from "../i18n";

/** One node of a document spec, as the catalogue defines it. */
type Node = { type: string; props?: Record<string, unknown>; children?: Node[] };

const str = (v: unknown) => (typeof v === "string" ? v : v == null ? "" : String(v));
const arr = <T,>(v: unknown) => (Array.isArray(v) ? (v as T[]) : []);

/** Bold and paragraphs only; a document's words are text, never markup. */
function markdown(text: string): ReactNode {
  return text.split(/\n{2,}/).map((para, i) => (
    <p key={i}>
      {para.split(/(\*\*[^*]+\*\*)/).map((part, j) =>
        part.startsWith("**") && part.endsWith("**") ? <b key={j}>{part.slice(2, -2)}</b> : part,
      )}
    </p>
  ));
}

function children(node: Node): ReactNode {
  return node.children?.map((c, i) => <Part key={i} node={c} />);
}

function Part({ node }: { node: Node }): ReactNode {
  const p = node.props ?? {};
  switch (node.type) {
    case "Page":
      return (
        <article className="doc">
          <h1>{str(p.title)}</h1>
          {p.subtitle ? <p className="sub">{str(p.subtitle)}</p> : null}
          {children(node)}
        </article>
      );
    case "Section":
      return <section><h2>{str(p.title)}</h2>{children(node)}</section>;
    case "Markdown":
      return <div>{markdown(str(p.text))}</div>;
    case "Grid":
      return <div className="grid" style={{ "--cols": Number(p.columns) || 2 } as never}>{children(node)}</div>;
    case "Card":
      return <div className="cardd">{p.title ? <b>{str(p.title)}</b> : null}{children(node)}</div>;
    case "Stat":
      return <div className="stat"><span className="small soft">{str(p.label)}</span><b>{str(p.value)}</b><span className="small soft">{str(p.detail)}</span></div>;
    case "Callout":
      return <div className="callout"><b>{str(p.title)}</b><p>{str(p.text)}</p></div>;
    case "Timeline":
      return (
        <ol className="line">
          {arr<Record<string, unknown>>(p.items).map((it, i) => (
            <li key={i} style={{ "--k": "14px" } as never}>
              <div className="ev"><div><span className="will-t">{str(it.label)}</span><div>{str(it.title)}</div>{it.text ? <div className="small soft">{str(it.text)}</div> : null}</div></div>
            </li>
          ))}
        </ol>
      );
    case "Table":
      return (
        <table>
          <thead><tr>{arr<string>(p.columns).map((c) => <th key={c}>{c}</th>)}</tr></thead>
          <tbody>{arr<string[]>(p.rows).map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
        </table>
      );
    case "Sources":
      return (
        <ul className="list">
          {arr<Record<string, unknown>>(p.items).map((s, i) => (
            <li key={i} style={{ padding: "8px 0" }}>
              <a href={str(s.url)} target="_blank" rel="noreferrer noopener" style={{ textDecoration: "underline" }}>{str(s.title)}</a>
              {s.asOf ? <span className="small soft"> · {str(s.asOf)}</span> : null}
            </li>
          ))}
        </ul>
      );
    default:
      return <div className="later">{t("document.partLater", { part: node.type })}</div>;
  }
}

/** Draws a document from its spec with the parts the portal knows so far. */
export function DocumentView({ spec }: { spec: Record<string, unknown> }) {
  const root = spec.root as Node | undefined;
  return root ? <Part node={root} /> : <p className="soft">{t("document.empty")}</p>;
}
