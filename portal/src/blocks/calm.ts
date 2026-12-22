// What nobody came near is drawn too, one part at a time, while the reader does nothing: the
// browser's own print waits for nothing, so what is to be on paper has to be there before it.

/** For how long nothing is touched or scrolled before a part is drawn, and how long one may hold up the next. */
const QUIET = 700, PATIENCE = 6_000;
const TOUCHES = ["scroll", "wheel", "pointerdown", "pointermove", "touchmove", "keydown"];
/** Not every browser says when it is idle. */
const idle = (work: () => void) => { if ("requestIdleCallback" in window) requestIdleCallback(work); else work(); };

const waiting = new Set<() => void>();
let touched = 0, begun = 0, timer = 0;
const touch = () => { touched = performance.now(); };
const again = (ms: number) => { clearTimeout(timer); timer = window.setTimeout(() => idle(next), ms); };

function next() {
  const now = performance.now(), rest = touched + QUIET - now;
  if (rest > 0) return again(rest);
  if (now < begun + PATIENCE && document.querySelector(".docsheet [data-drawing]")) return again(60);
  begun = now;
  const [first] = waiting;
  first?.();
  if (waiting.size) again(60);
}

/** Calls `draw` once the page is calm and it is its turn, unless what is returned was called before. */
export function whenCalm(draw: () => void): () => void {
  const mine = () => { off(); draw(); };
  const off = () => {
    if (!waiting.delete(mine) || waiting.size) return;
    clearTimeout(timer);
    TOUCHES.forEach((e) => removeEventListener(e, touch, true));
  };
  if (!waiting.size) {
    touch();
    TOUCHES.forEach((e) => addEventListener(e, touch, { capture: true, passive: true }));
    again(QUIET);
  }
  waiting.add(mine);
  return off;
}
