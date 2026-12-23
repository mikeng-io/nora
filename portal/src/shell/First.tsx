import { useEffect, useRef, type ReactNode } from "react";
import { tied } from "../thread/poses";
import { t, type MessageKey } from "../i18n";
import { DRAWN, type Drawing } from "./drawings";

/** A whole page before there is anything on it: what will stand there, drawn, and what brings it. The ribbon behind the page begins in the drawing. */
export function First({ of, title, children }: { of: Drawing; title: MessageKey; children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const moved = () => tied.set(tied.get() + 1), size = new ResizeObserver(moved);
    size.observe(box.current!);
    return () => { size.disconnect(); moved(); };
  }, []);
  return (
    <div className="nothing begins" data-of={of} ref={box}>
      {DRAWN[of]}
      <div className="firstwords"><h2>{t(title)}</h2>{children}</div>
    </div>
  );
}
