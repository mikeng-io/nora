// What is drawn only once a reader comes near it. It stands apart from ./shared.tsx, which brings what reads prose with it, for the first page needs only this.
import { createContext, use, useEffect, useRef, useState, type ReactNode } from "react";
import type { Schemas } from "../api/client";
import { onPaper } from "../shell/dark";
import { whenCalm } from "./calm";

export type Blob = Schemas["DocumentBlobRef"];
/** What is being read: the document, or the message a card came in, whose ticks these are, and where its pictures are fetched. */
export const Reading = createContext<{ id: string | null; blobs: Blob[]; ticks?: string }>({ id: null, blobs: [] });

/** Whether a reader has come near a place on the page; for what is part of a whole that will be printed, also once the page is calm. */
export function useNear(whole = false) {
  const [near, setNear] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (near) return;
    const view = new IntersectionObserver(([e]) => { if (e?.isIntersecting) setNear(true); }, { rootMargin: "700px 0px" });
    view.observe(box.current!);
    const off = whole ? whenCalm(() => setNear(true)) : undefined;
    return () => { view.disconnect(); off?.(); };
  }, [near, whole]);
  return [box, near] as const;
}

/** Holds back what is costly to draw until a reader comes near it, or the page of a document is calm. On paper everything is there. */
export function Near({ children, high }: { children: ReactNode; high: number }) {
  const paper = onPaper.use();
  const [box, near] = useNear(use(Reading).id !== null);
  const drawn = near || paper;
  return <div ref={box} className="bk-near" style={drawn ? undefined : { minHeight: high }}>{drawn && children}</div>;
}
