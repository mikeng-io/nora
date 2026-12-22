import { ChevronDown } from "lucide-react";
import { useEffect, useMemo, useState, type RefObject } from "react";
import type { Root } from "../blocks/blocks";
import { t } from "../i18n";

/** From this many sections on, a document is long enough to be walked by a list of them. */
const LONG = 4;

/** The headed sections of a document, by their place among all of its top-level ones. */
export const contentsOf = (root: Root) => {
  const named = root.children.filter((c) => c.type === "Section").flatMap((c, at) => { const { title } = c.props as { title?: string }; return title ? [{ at, title }] : []; });
  return named.length < LONG ? [] : named;
};

/** Goes to a section, and says which one is being read. */
export function Contents({ root, sheet }: { root: Root; sheet: RefObject<HTMLElement | null> }) {
  const all = useMemo(() => contentsOf(root), [root]);
  const [here, setHere] = useState(0);
  const sections = () => [...sheet.current?.querySelectorAll<HTMLElement>(".doc > section") ?? []];
  useEffect(() => {
    if (!all.length) return;
    const view = new IntersectionObserver((seen) => {
      for (const e of seen) if (e.isIntersecting) setHere(sections().indexOf(e.target as HTMLElement));
    }, { rootMargin: "-20% 0px -70%" });
    sections().forEach((s) => view.observe(s));
    return () => view.disconnect();
  }, [all]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!all.length) return null;
  const go = (at: number) => {
    const to = sections()[at];
    // What comes near is laid out only then and moves the rest, so it is gone to until it stays.
    const until = performance.now() + 400;
    const settle = () => { to?.scrollIntoView(); if (performance.now() < until) requestAnimationFrame(settle); };
    settle();
    to?.querySelector<HTMLElement>("h2")?.focus({ preventScroll: true });
  };
  const items = <ol>{all.map(({ at, title }) => <li key={at}><button type="button" dir="auto" aria-current={here === at || undefined} onClick={() => go(at)}>{title}</button></li>)}</ol>;
  return (
    <nav className="contents" aria-label={t("document.contents")}>
      <details><summary>{t("document.contents")}<ChevronDown className="i" aria-hidden="true" /></summary>{items}</details>
      <div><h2>{t("document.contents")}</h2>{items}</div>
    </nav>
  );
}
