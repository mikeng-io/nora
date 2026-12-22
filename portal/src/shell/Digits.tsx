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
        {[...text].map((c, i) => (/\d/.test(c)
          ? <span key={i} className="digit"><i style={{ "--d": Number(c), transitionDelay: `${nth++ * 60}ms` } as React.CSSProperties}>{"0123456789".split("").map((d) => <u key={d}>{d}</u>)}</i></span>
          : <span key={i}>{c}</span>))}
      </span>
    </span>
  );
}
