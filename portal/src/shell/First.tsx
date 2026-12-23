import { useEffect, useRef, type ReactNode } from "react";
import { tied } from "../thread/poses";
import { t, type MessageKey } from "../i18n";
import { DRAWN, type Drawing } from "./drawings";

/** Nobody shares a room with Nora yet. Of rooms that came only in part, that is not known. */
export const NoRooms = ({ complete }: { complete: boolean }) => (complete
  ? <First of="rooms" title="threads.noRooms"><p className="soft">{t("threads.noRoomsBrings")}</p></First>
  : <p className="small soft">{t("read.partly")}</p>);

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
