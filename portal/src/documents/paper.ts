import { useEffect } from "react";
import { flushSync } from "react-dom";
import { markLinksForPrint } from "../../../app/src/lib/documents/print";
import { onPaper } from "../shell/dark";
import { store } from "../shell/store";

/** How long nothing more may come of the maps and diagrams before the page is printed without the rest. */
const PATIENCE = 15_000;
/** Whether what goes on paper is still being drawn. */
export const preparing = store(false);

/** Opens the browser's print once everything that has to be drawn is there, and drawn light, unless the page is left first. */
export async function print() {
  if (preparing.get()) return;
  preparing.set(true);
  onPaper.set(true);
  let left = Infinity, came = Date.now();
  do {
    await new Promise((r) => setTimeout(r, 120));
    const now = document.querySelectorAll(".docsheet.waiting, .docsheet [data-drawing]").length;
    if (now < left) came = Date.now();
    left = now;
  } while (onPaper.get() && left && Date.now() - came < PATIENCE);
  preparing.set(false);
  if (onPaper.get()) window.print();
}

/** While a document is open, whichever way the browser's print is reached, it gets the whole of it: light, with nothing left closed. Says whether that is now. Once something else is read, by the name of it, what was asked for is not printed any more. */
export function usePaper(read: string) {
  useEffect(() => {
    let opened: Element[] = [];
    const before = () => {
      flushSync(() => onPaper.set(true));
      const sheet = document.querySelector(".docsheet");
      if (sheet) markLinksForPrint(sheet);
      opened = [...sheet?.querySelectorAll("details:not([open])") ?? []];
      opened.forEach((d) => d.setAttribute("open", ""));
    };
    const after = () => {
      opened.forEach((d) => d.removeAttribute("open"));
      onPaper.set(false);
    };
    // The browser's own key would not wait for a map that nobody has come near.
    const key = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "p" || !(e.metaKey || e.ctrlKey) || e.shiftKey || e.altKey) return;
      e.preventDefault();
      void print();
    };
    addEventListener("beforeprint", before);
    addEventListener("afterprint", after);
    addEventListener("keydown", key);
    return () => {
      removeEventListener("beforeprint", before);
      removeEventListener("afterprint", after);
      removeEventListener("keydown", key);
      after();
    };
  }, [read]);
  return onPaper.use();
}
