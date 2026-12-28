import { Check, CircleAlert, Clock, Info, TriangleAlert } from "lucide-react";
import { createContext, use, useEffect, useState, type ComponentPropsWithoutRef, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import { t } from "../i18n";
import { blobUrl } from "../api/pictures";
import type { Mark } from "./blocks";
import { Reading } from "./near";

export { Near, Reading, useNear, type Blob } from "./near";

/** Whether it is an earlier version of a document that is being read. */
export const Past = createContext(false);
/** Whether a block already stands on a panel, so that nothing draws another inside it. */
export const Inside = createContext(false);
/** How deep the next heading is. */
export const Level = createContext(2);
/** Whether a document is only shown as a small preview card, so its own headings stay out of the page outline. */
export const Preview = createContext(false);

const MARK = { note: Info, good: Check, care: TriangleAlert, late: Clock, risk: CircleAlert };
/** A mark is told apart by its shape and its name, never by its colour alone. */
export function Marked({ mark }: { mark: Mark | undefined }) {
  if (!mark) return null;
  const Icon = MARK[mark];
  return <span className="bk-mark" data-mark={mark} role="img" aria-label={t(`block.mark.${mark}`)}><Icon className="i" aria-hidden="true" /></span>;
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
const MARKDOWN_PREVIEW = {
  ...MARKDOWN,
  h1: "p", h2: "p", h3: "p", h4: "p", h5: "p", h6: "p",
} as const;
type Tree = { children: { type: string; properties?: Record<string, unknown> }[] };
/** Each paragraph, heading or list is read from the side its own script begins at. */
const sides = () => (tree: Tree) => tree.children.forEach((c) => { if (c.type === "element") c.properties = { ...c.properties, dir: "auto" }; });
/** Prose. Its markup is never HTML, and its links open outside. */
export function Words({ text }: { text: string }) {
  const preview = use(Preview);
  return <div className="words"><ReactMarkdown rehypePlugins={[sides]} urlTransform={(url, key) => (key === "href" && WEB.test(url) ? url : "")} components={preview ? MARKDOWN_PREVIEW : MARKDOWN}>{text}</ReactMarkdown></div>;
}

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
