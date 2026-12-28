import { LoaderCircle } from "lucide-react";
import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import Skeleton from "react-loading-skeleton";
import "react-loading-skeleton/dist/skeleton.css";
import { t } from "../i18n";
import { opening } from "./opening";

/** Since when something on the page is still to come. What takes the place of another goes on in its beat, instead of beginning anew. */
let began = 0, there = 0;

type Like = "list" | "rows" | "leaves" | "words" | "line" | "talk" | "page" | "map" | "wall";
const WIDE = ["62%", "48%", "74%"], SHORT = ["38%", "52%", "30%"];
const Face = ({ size }: { size: number }) => <Skeleton circle width={size} height={size} />;
const Entry = (n: number) => <><Face size={36} /><span className="ln"><Skeleton width={SHORT[n % 3]} height={14} /><Skeleton width={WIDE[n % 3]} height={11} /></span></>;
/** What one of each looks like before its words and faces are there, about as high as what takes its place. */
const SHAPES: Record<Like, (n: number) => ReactNode> = {
  list: Entry,
  page: (n) => (n ? Entry(n) : <span className="ln"><Skeleton width="min(46%, 340px)" height={28} /><Skeleton width="min(30%, 220px)" height={14} /></span>),
  rows: (n) => <span className="ln"><Skeleton width={SHORT[n % 3]} height={20} /><Skeleton width={WIDE[n % 3]} height={13} /><span className="fc"><Face size={28} /><Face size={28} /><Face size={28} /></span></span>,
  words: (n) => <Skeleton width={["92%", "78%", "86%"][n % 3]} height={13} />,
  line: (n) => <Skeleton width={WIDE[n % 3]} height={13} />,
  leaves: () => <Skeleton height={264} borderRadius={12} />,
  talk: (n) => <Skeleton width={WIDE[n % 3]} height={44} borderRadius={20} />,
  wall: () => <Skeleton height={220} borderRadius={12} />,
  // The set's own, without what puts its class names together: every page loads this.
  map: () => <LoaderCircle className="wheel" data-slot="spinner" />,
};

/** The shape of what Nora is still asked for, where it will be. It shows itself only after a moment, so an answer that is quick is not announced.
    The shape of a whole page is announced to those who cannot see it; a part of one says what it waits for only where it is come upon. */
export function Waiting({ what, like = "list", many = like === "list" ? 2 : like === "map" ? 1 : 3 }: { what?: string; like?: Like; many?: number }) {
  const [since] = useState(() => {
    // The shape that stood before the app was here is taken over as it is.
    if (!there) began = opening() ? 0 : performance.now();
    return Math.round(began - performance.now());
  });
  useEffect(() => { there++; return () => { there--; }; }, []);
  return (
    <div className="tacked" data-like={like} style={{ "--since": `${since}ms` } as CSSProperties}>
      {what && <span className="sr" role={like === "page" ? "status" : undefined}>{t("read.coming", { what })}</span>}
      {Array.from({ length: many }, (_, i) => <div key={i} aria-hidden="true">{SHAPES[like](i)}</div>)}
    </div>
  );
}

/** Beside what is waited for before anybody is signed in: after half a second it says that Nora may still have to wake up, and about how long that takes.
    Where nothing keeps her running she is started by the first question. `over`: it lies over the shape of the page. */
export function Waking({ over = false }: { over?: boolean }) {
  const [late, setLate] = useState(false);
  useEffect(() => { const timer = setTimeout(() => setLate(true), 500); return () => clearTimeout(timer); }, []);
  return <p className={over ? "waking small" : "small soft"} role="status">{late && t("who.waking")}</p>;
}

/** Read for the first time. One that failed and is asked again is not: what stands on the page stays where it is. */
export const first = (read: { isLoading: boolean; isFetched: boolean }) => read.isLoading && !read.isFetched;

const Thread = ({ d }: { d: string }) => <svg viewBox="0 0 96 36" fill="none" aria-hidden="true"><path d={d} /></svg>;

/** A thread that was cut. */
export const Cut = () => <Thread d="M2 24C14 6 24 30 38 18m0 0 5-5m-5 5 7 1M94 14C82 28 72 8 58 20m0 0-5 5m5-5-7-1" />;

/** Nora answered, and there is nothing: a thread with nothing on it, or what else is `drawn`. A whole page that is empty is drawn large (./First.tsx). */
export const Nothing = ({ children, drawn }: { children: ReactNode; drawn?: ReactNode }) => <div className="nothing">{drawn ?? <Thread d="M2 24C16 4 28 34 44 20S68 4 78 16s-10 16-14 6 14-14 30-8" />}<div className="soft">{children}</div></div>;

/** What was asked for by its address is not there, or not for this person. `title` stands as the page's own heading when none is shown above it. */
export const NotThere = ({ title, children }: { title?: string; children?: ReactNode }) => (
  <div className="nothing">
    <Cut />
    {title && <h1>{title}</h1>}
    {children && <div className="soft">{children}</div>}
  </div>
);
