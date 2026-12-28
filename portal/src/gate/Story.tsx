import type { CSSProperties } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { inLanguage } from "../i18n";

const words = inLanguage((l) => new Intl.Segmenter(l, { granularity: "word" }));
/** A sentence in the pieces it may break between: its words, each with what follows it. */
function pieces(text: string): string[] {
  const all: string[] = [];
  for (const { segment, isWordLike } of words().segment(text)) isWordLike || !all.length ? all.push(segment) : all.push(all.pop() + segment);
  return all;
}

export const Mark = () => <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>;

/** What is behind the way in, beside it: a plan as one thread. From the line `from` on it is what comes, or what she does. */
export const Story = ({ title, gist, lines, from }: { title: string; gist: string; lines: string[]; from: number }) => (
  <section className="story">
    <Mark />
    <h1 aria-label={title}>{pieces(title).map((w, i) => <span key={i} aria-hidden="true"><span style={{ animationDelay: `${i * 70}ms` }}>{w.trimEnd()}</span>{w.endsWith(" ") && " "}</span>)}</h1>
    <p className="gist">{gist}</p>
    <ol>
      {lines.map((line, i) => <li key={line} className={i >= from ? "will" : undefined} style={{ "--at": `${480 + i * 170}ms` } as CSSProperties}>{line}</li>)}
    </ol>
  </section>
);
