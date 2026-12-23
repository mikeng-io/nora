// Where on the page somebody was when the browser threw it away, as a phone does with an app in the background. The browser's own
// step in its history holds the number, so it is gone with that step and says nothing of the page.
type Step = { place?: number } | null;

/** How long what is read may take to fill the page again, in ms. */
const FILLING = 5_000;

/** Notes the place whenever they stop there, for a page that goes is not always told. Past the router, which takes any change of the step for a move. */
export function keepPlace() {
  const keep = () => History.prototype.replaceState.call(history, { ...(history.state as Step), place: Math.round(scrollY) }, "");
  for (const when of ["scrollend", "visibilitychange"]) document.addEventListener(when, keep);
}

/** Goes back there after a reload, as soon as there is that much of the page, unless somebody has begun to move by themselves. */
export function putBack() {
  const place = (history.state as Step)?.place;
  if (!place) return;
  const own = ["wheel", "touchstart", "keydown", "pointerdown"], root = document.documentElement;
  const grown = new ResizeObserver(() => { if (root.scrollHeight - innerHeight >= place) { scrollTo(0, place); stop(); } });
  const stop = () => { grown.disconnect(); clearTimeout(over); own.forEach((e) => removeEventListener(e, stop)); };
  const over = setTimeout(stop, FILLING);
  own.forEach((e) => addEventListener(e, stop, { passive: true }));
  grown.observe(document.body);
}
