/** How long a page that is still being read may take to say what it is called, in ms. */
const READING = 10_000;

/** Whether a finger or a mouse was used last. A ring around a heading helps only somebody who goes by keys. */
let pointed = false;
addEventListener("pointerdown", () => { pointed = true; }, true);
addEventListener("keydown", () => { pointed = false; }, true);

/** Puts the focus on the page itself: on its heading, or on all of it where that cannot be seen or is not there yet. True once it is on the heading. */
export function toPage(): boolean {
  const main = document.querySelector<HTMLElement>("main");
  for (const at of [main?.querySelector<HTMLElement>("h1"), main]) {
    if (!at) continue;
    at.tabIndex = -1;
    // What was read of the page before keeps its place, so nothing scrolls. `focusVisible` is newer than the types.
    at.focus({ preventScroll: true, ...(pointed && { focusVisible: false }) } as FocusOptions);
    if (document.activeElement === at) return at !== main;
  }
  return false;
}

let watch: MutationObserver | undefined, over: ReturnType<typeof setTimeout> | undefined;
const stop = () => { watch?.disconnect(); clearTimeout(over); };

/** Another page has opened: the focus goes to its heading, which a screen reader then says. One that is still being read has it as soon as it is
    there, unless somebody has gone on by then. */
export function arrive() {
  stop();
  let left = document.activeElement;
  const seek = () => {
    const at = document.activeElement;
    // Whoever writes goes on writing, also when they went back a page, and a conversation over the page keeps what it has.
    if (at?.matches("input, textarea, [contenteditable]") || (at && at !== document.body && at !== left) || document.querySelector("main[inert]")) return stop();
    if (toPage()) return stop();
    left = document.activeElement;
  };
  watch = new MutationObserver(seek);
  watch.observe(document.body, { childList: true, subtree: true });
  over = setTimeout(stop, READING);
  seek();
}
