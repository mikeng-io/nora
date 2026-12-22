import { useMemo, type CSSProperties } from "react";
import type { Props } from "./blocks";
import { layOut } from "./axis";
import { Marked } from "./shared";

/** Everyone's time side by side along one axis; where there is no room for that, one after another with the times in words. */
export function Schedule({ props }: { props: Props<"Schedule"> }) {
  const { times, heights, lanes } = useMemo(() => layOut(props), [props]);
  let column = 2;
  return (
    <figure className="bk-schedule">
      <figcaption dir="auto">{props.caption}</figcaption>
      <div role="region" tabIndex={0} aria-label={props.caption} style={{ "--lanes": lanes.reduce((sum, l) => sum + l.tracks, 0), "--rows": heights.map((h) => `minmax(${h}px, auto)`).join(" ") } as CSSProperties}>
        {times.map((time, i) => time && <time key={i} aria-hidden="true" style={{ gridRow: i + 2 }}>{time}</time>)}
        {lanes.map((lane, i) => {
          const at = column;
          column += lane.tracks;
          return (
            <div key={i} role="group" aria-label={lane.name} className="bk-lane" style={{ "--at": `${at} / span ${lane.tracks}` } as CSSProperties}>
              <i aria-hidden="true" />
              <b dir="auto">{lane.name}</b>
              {lane.blocks.map((b, j) => (
                <div key={j} className="bk-span" dir="auto" data-mark={b.mark} style={{ gridRow: `${b.row + 2} / ${b.end + 2}`, gridColumn: at + b.track }}>
                  <span><Marked mark={b.mark} />{b.title}</span>
                  <span className="soft"><bdi dir="ltr">{b.from}–{b.to}</bdi></span>
                  {b.note && <span className="soft">{b.note}</span>}
                </div>
              ))}
            </div>
          );
        })}
      </div>
    </figure>
  );
}
