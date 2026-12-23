import { Check, CircleAlert, Clock, Info, TriangleAlert } from "lucide-react";
import { createContext, use, useEffect, useRef, useState, type ComponentPropsWithoutRef, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import type { Schemas } from "../api/client";
import { t } from "../i18n";
import { onPaper } from "../shell/dark";
import { blobUrl } from "../api/pictures";
import type { Mark } from "./blocks";
import { whenCalm } from "./calm";

export type Blob = Schemas["DocumentBlobRef"];
/** What is being read: the document, or the message a card came in, whose ticks these are, and where its pictures are fetched. */
export const Reading = createContext<{ id: string | null; blobs: Blob[]; ticks?: string }>({ id: null, blobs: [] });
/** Whether it is an earlier version of a document that is being read. */
export const Past = createContext(false);
/** Whether a block already stands on a panel, so that nothing draws another inside it. */
export const Inside = createContext(false);
/** How deep the next heading is. */
export const Level = createContext(2);

const MARK = { note: Info, good: Check, care: TriangleAlert, late: Clock, risk: CircleAlert };
/** A mark is told apart by its shape and its name, never by its colour alone. */
export function Marked({ mark }: { mark: Mark | undefined }) {
  if (!mark) return null;
  const Icon = MARK[mark];
  return <span className="bk-mark" data-mark={mark} role="img" aria-label={t(`block.mark.${mark}`)}><Icon className="i" aria-hidden="true" /></span>;
}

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

export const Out = ({ href, children }: { href: string; children: ReactNode }) => <a href={href} target="_blank" rel="noreferrer noopener nofollow">{children}</a>;

const WEB = /^(https?:|mailto:)/i;
type Given<T extends "a" | "img" | "pre" | "code"> = ComponentPropsWithoutRef<T> & { node?: { children?: unknown[]; data?: { meta?: unknown } } };
/** Code says which language it is in, as far as it was written. */
function Code({ children, node }: Given<"pre">) {
  const code = node?.children?.[0] as { properties?: { className?: string[] }; data?: { meta?: string } } | undefined;
  const named = [code?.properties?.className?.[0]?.replace("language-", ""), code?.data?.meta].filter(Boolean).join(" ");
  return <figure className="bk-code">{named && <figcaption dir="auto">{named}</figcaption>}<pre tabIndex={0} aria-label={named || t("block.code")}>{children}</pre></figure>;
}
const MARKDOWN = {
  a: ({ href, children }: Given<"a">) => (href ? <Out href={href}>{children}</Out> : <span>{children}</span>),
  // A picture is never fetched from an address, so only what it shows is said.
  img: ({ alt }: Given<"img">) => <span>{alt}</span>,
  pre: Code,
  h1: "h3", h2: "h3", h3: "h4", h4: "h5", h5: "h6",
} as const;
type Tree = { children: { type: string; properties?: Record<string, unknown> }[] };
/** Each paragraph, heading or list is read from the side its own script begins at. */
const sides = () => (tree: Tree) => tree.children.forEach((c) => { if (c.type === "element") c.properties = { ...c.properties, dir: "auto" }; });
/** Prose. Its markup is never HTML, and its links open outside. */
export const Words = ({ text }: { text: string }) => (
  <div className="words"><ReactMarkdown rehypePlugins={[sides]} urlTransform={(url, key) => (key === "href" && WEB.test(url) ? url : "")} components={MARKDOWN}>{text}</ReactMarkdown></div>
);

/** A picture out of custody, or in its place that it is not there. One that did not arrive may still be there, so it is asked for again once there is a network. */
export function Photo({ of: { media, alt }, near = false }: { of: { media: string; alt: string }; near?: boolean }) {
  const held = use(Reading).blobs.find((b) => b.hash.startsWith(media));
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!failed) return;
    const again = () => setFailed(false);
    addEventListener("online", again);
    return () => removeEventListener("online", again);
  }, [failed]);
  const url = held && blobUrl(held.key);
  if (!url || failed) {
    const why = t(url ? "block.pictureFailed" : "block.noPicture");
    return <span className="bk-gone" role="img" aria-label={`${alt}. ${why}`}><span dir="auto">{alt}</span><small>{why}</small></span>;
  }
  return <img src={url} alt={alt} loading={near ? "eager" : "lazy"} decoding="async" onError={() => setFailed(true)} />;
}
