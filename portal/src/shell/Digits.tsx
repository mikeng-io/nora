import { useEffect, useRef, useState } from "react";

/** A value whose figures roll into place when it comes into view. It is read out as it is written. */
export function Digits({ text }: { text: string }) {
  const box = useRef<HTMLSpanElement>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const view = new IntersectionObserver(([e]) => { if (e?.isIntersecting) { setSeen(true); view.disconnect(); } });
    view.observe(box.current!);
    return () => view.disconnect();
  }, []);
  let nth = 0;
  return (
    <span ref={box} className="digits" data-seen={seen || undefined}>
      <span className="sr">{text}</span>
      <span aria-hidden="true">
        {/* Words stay whole, and the figures of a number go from left to right in every script. */}
        {text.split(/(\d(?:[\d.,:]*\d)?)/).map((run, i) => (i % 2 === 0 ? <span key={i}>{run}</span> : <span key={i} dir="ltr">{[...run].map((c, j) => (/\d/.test(c)
          ? <span key={j} className="digit"><i style={{ "--d": Number(c), transitionDelay: `${nth++ * 60}ms` } as React.CSSProperties}>{"0123456789".split("").map((d) => <u key={d}>{d}</u>)}</i></span>
          : <span key={j}>{c}</span>))}</span>))}
      </span>
    </span>
  );
}
