import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import { Drawn } from "../blocks/registry";
import { Reading, type Blob } from "../blocks/shared";
import { t } from "../i18n";
import { useModal } from "../shell/modal";
import { keyTo, swiped, type Slide } from "./slides";

type Given = { id: string; blobs: Blob[]; name: string; note?: string | undefined; slides: Slide[]; at: number; go: (to: number) => void; leave: () => void };
/** Something wider than its place, which a finger or an arrow moves across: a table, a diagram, code. */
const across = (el: Element) => { const wide = el.closest("[role=region], pre, .bk-drawn"); return !!wide && wide.scrollWidth > wide.clientWidth + 1; };
/** Whether what has the focus has a use of its own for a key: a button is pressed, a box is ticked, something wide is moved. */
const uses = (key: string, el: Element) => (key === " " || key === "Enter" ? !!el.closest("button, a, summary, label") : across(el));

/** A document over the whole screen, one section at a time. */
export default function Deck({ id, blobs, name, note, slides, at, go, leave }: Given) {
  const box = useRef<HTMLDialogElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const touch = useRef<[number, number] | null>(null);
  const read = useMemo(() => ({ id, blobs }), [id, blobs]);
  const left = useRef(leave);
  left.current = leave;
  useModal(box);
  useEffect(() => {
    const whole = stage.current!;
    scroller.current!.focus();
    // The browser gives its whole screen only to somebody who has just asked, and some never do.
    if (navigator.userActivation?.isActive) whole.requestFullscreen?.().catch(() => {});
    const change = () => { if (!document.fullscreenElement) left.current(); };
    whole.addEventListener("fullscreenchange", change);
    return () => {
      whole.removeEventListener("fullscreenchange", change);
      if (document.fullscreenElement) void document.exitFullscreen();
    };
  }, []);
  useEffect(() => { scroller.current!.scrollTo(0, 0); }, [at]);
  const slide = slides[at]!;
  /** A finger that only taps asks for no other slide, and to open the same one anew would take what it taps from under it. */
  const step = (by: number) => { if (by && slides[at + by]) go(at + by); };
  return (
    <dialog
      ref={box} className="slides" aria-label={t("slides.label", { title: name })} onCancel={(e) => { e.preventDefault(); leave(); }}
      onKeyDown={(e) => {
        const to = keyTo(e, at, slides.length);
        if (to === null || uses(e.key, e.target as Element)) return;
        e.preventDefault();
        // A slide longer than the screen is read to its end before the next one comes.
        const el = scroller.current!, room = to > at ? el.scrollHeight - el.clientHeight - el.scrollTop : el.scrollTop;
        if (!/Left|Right|Home|End/.test(e.key) && room > 2) el.scrollBy({ top: Math.sign(to - at) * el.clientHeight * 0.8 });
        else if (to !== at) go(to);
      }}
      onTouchStart={(e) => { touch.current = across(e.target as Element) ? null : [e.touches[0]!.clientX, e.touches[0]!.clientY]; }}
      onTouchEnd={(e) => { const to = e.changedTouches[0]!; if (touch.current) step(swiped(to.clientX - touch.current[0], to.clientY - touch.current[1])); touch.current = null; }}
    >
      <div ref={stage} className="stage">
        <div ref={scroller} className="slide" tabIndex={-1}>
          <div key={at} className={at ? "doc" : "opening"}>
            <Reading value={read}>{slide.parts.map((part, i) => <Drawn key={i} of={part} />)}</Reading>
          </div>
        </div>
        <div className="slidebar">
          <p className="soft"><b dir="auto">{name}</b>{note && <span>{note}</span>}</p>
          <button type="button" className="ib" aria-disabled={at === 0} onClick={() => step(-1)} aria-label={t("slides.previous")}><ChevronLeft className="i" aria-hidden="true" /></button>
          <span className="mono" role="status"><span className="sr">{t("slides.at", { title: slide.title, at: at + 1, all: slides.length })}</span><span aria-hidden="true">{t("block.of", { value: at + 1, max: slides.length })}</span></span>
          <button type="button" className="ib" aria-disabled={at === slides.length - 1} onClick={() => step(1)} aria-label={t("slides.next")}><ChevronRight className="i" aria-hidden="true" /></button>
          <button type="button" className="ib" onClick={leave} aria-label={t("slides.leave")}><X className="i" aria-hidden="true" /></button>
          <i style={{ transform: `scaleX(${(at + 1) / slides.length})` }} aria-hidden="true" />
        </div>
      </div>
    </dialog>
  );
}
