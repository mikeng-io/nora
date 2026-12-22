import { useEffect } from "react";
import { flushSync } from "react-dom";
import { markLinksForPrint } from "../../../app/src/lib/documents/print";
import { onPaper } from "../shell/dark";

/** How long a map or a diagram may take before the page is printed without waiting for it. */
const PATIENCE = 8_000;

/** Opens the browser's print once everything that has to be drawn is there, and drawn light. */
export async function print() {
  onPaper.set(true);
  const until = Date.now() + PATIENCE;
  do await new Promise((r) => setTimeout(r, 120)); while (Date.now() < until && document.querySelector(".docsheet [data-drawing]"));
  window.print();
}

/** While a document is open, whichever way the browser's print is reached, it gets the whole of it: light, with nothing left closed. Says whether that is now. */
export function usePaper() {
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
  }, []);
  return onPaper.use();
}
