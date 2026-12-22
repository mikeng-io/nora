import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useRef, useState } from "react";
import { swiped } from "../documents/slides";
import { t } from "../i18n";
import { useModal } from "../shell/modal";
import type { Props } from "./blocks";
import { Photo } from "./shared";

type Item = Props<"Pictures">["items"][number];

/** One picture whole, or several as a gallery. Each opens large. */
export function Pictures({ props: { caption, items } }: { props: Props<"Pictures"> }) {
  const [open, setOpen] = useState<number | null>(null);
  return (
    <figure className="bk-pictures">
      <div className="bk-gallery" data-many={Math.min(items.length, 4)}>
        {items.map((it, i) => (
          <figure key={i}>
            <button type="button" onClick={() => setOpen(i)} aria-label={t("block.enlarge", { picture: it.alt })}><Photo of={it} /></button>
            {it.caption && <figcaption dir="auto">{it.caption}</figcaption>}
          </figure>
        ))}
      </div>
      {caption && <figcaption dir="auto">{caption}</figcaption>}
      {open !== null && <Large items={items} at={open} go={setOpen} />}
    </figure>
  );
}

/** Over the whole page. Its keys are its own, so that a slide beneath it stays where it is. */
function Large({ items, at, go }: { items: Item[]; at: number; go: (to: number | null) => void }) {
  const box = useRef<HTMLDialogElement>(null);
  const touch = useRef<[number, number] | null>(null);
  const item = items[at]!;
  const step = (by: number) => { if (items[at + by]) go(at + by); };
  useModal(box);
  return (
    <dialog
      ref={box} className="bk-large" aria-label={item.alt} onCancel={(e) => { e.stopPropagation(); go(null); }} onClick={(e) => e.target === box.current && go(null)}
      onKeyDown={(e) => { e.stopPropagation(); if (e.key === "ArrowRight") step(1); if (e.key === "ArrowLeft") step(-1); }}
      onTouchStart={(e) => { e.stopPropagation(); touch.current = [e.touches[0]!.clientX, e.touches[0]!.clientY]; }}
      onTouchEnd={(e) => { e.stopPropagation(); const [x, y] = touch.current ?? [0, 0], to = e.changedTouches[0]!; if (touch.current) step(swiped(to.clientX - x, to.clientY - y)); touch.current = null; }}
    >
      <figure key={at} className="swap">
        <Photo of={item} near />
        <figcaption dir="auto">{item.caption ?? item.alt}</figcaption>
      </figure>
      <button type="button" className="ib shut" onClick={() => go(null)} aria-label={t("block.shut")}><X className="i" aria-hidden="true" /></button>
      {items.length > 1 && <>
        <button type="button" className="ib prev" aria-disabled={at === 0} onClick={() => step(-1)} aria-label={t("block.previous")}><ChevronLeft className="i" aria-hidden="true" /></button>
        <button type="button" className="ib next" aria-disabled={at === items.length - 1} onClick={() => step(1)} aria-label={t("block.next")}><ChevronRight className="i" aria-hidden="true" /></button>
      </>}
    </dialog>
  );
}
