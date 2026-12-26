// What came with a message: a picture, a voice message, a file. Nora says what it is and, where she looked, what it shows.
import { CatchBoundary } from "@tanstack/react-router";
import { AudioLines, File, FileText, Film, Image, Mic, Play, Sticker, Vote, type LucideIcon } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import type { Schemas } from "../api/client";
import { blobUrl } from "../api/pictures";
import { t, type MessageKey } from "../i18n";
import { lasts, ratioOf } from "../pictures/data";
import { Broken } from "../shell/Lost";

export type SentWith = Schemas["SentWith"];
type Picture = Schemas["AttachedPicture"];
const KINDS: Record<SentWith["kind"], [LucideIcon, MessageKey]> = {
  image: [Image, "sent.image"], gif: [Film, "sent.gif"], video: [Film, "sent.video"], audio: [AudioLines, "sent.audio"], voice: [Mic, "sent.voice"],
  document: [FileText, "sent.document"], file: [File, "sent.file"], sticker: [Sticker, "sent.sticker"], poll: [Vote, "graph.what.poll"],
};

/** What it shows, or while that is not known what kind of thing it is. */
export const sentName = ({ kind, description }: SentWith): string => description ?? t(KINDS[kind][1]);

export function Sent({ things }: { things: readonly SentWith[] }) {
  return things.map((thing, i) => {
    const Icon = KINDS[thing.kind][0];
    return <span key={i} className="came"><Icon className="i" aria-hidden="true" /><span className="cutoff">{sentName(thing)}</span></span>;
  });
}

/** A picture or a video that came with a message, with who sent it, where and when as far as that is told. */
export type Shot = {
  key: string; thing: SentWith & { picture: Picture };
  by: Schemas["PersonRef"] | "nora" | null; room?: Schemas["RoomRef"] | null | undefined; at: string | null;
};
export const shotsOf = (of: string, things: readonly SentWith[], from: Pick<Shot, "by" | "room" | "at">): Shot[] =>
  things.flatMap((thing, i) => (thing.picture ? [{ key: `${of}/${i}`, thing: thing as Shot["thing"], ...from }] : []));

/** The small copy; where there is none, or it cannot be read, a quiet tile with what it is. Without a name it is decoration. */
export function Copy({ picture: { kind, small }, name }: { picture: Picture; name?: string }) {
  const [broke, setBroke] = useState(false), src = small && blobUrl(small.key);
  const Icon = kind === "video" ? Film : Image;
  if (src && !broke) return <img src={src} alt={name ?? ""} loading="lazy" decoding="async" onError={() => setBroke(true)} />;
  return <span className="bare"><Icon className="i" aria-hidden="true" />{name && <span>{name}</span>}</span>;
}

export const Length = ({ picture: { kind, seconds } }: { picture: Picture }) =>
  kind === "video" ? <span className="film mono"><Play aria-hidden="true" />{seconds != null && lasts(seconds)}</span> : null;

/** Pictures side by side, each in its own shape; its room is kept before it has come. */
export function Shots({ shots, open }: { shots: Shot[]; open: (key: string, from: HTMLElement) => void }) {
  return shots.length > 0 && (
    <div className="came-shots">
      {shots.map(({ key, thing }) => (
        <button key={key} type="button" className="came-pic" aria-haspopup="dialog" style={{ "--r": ratioOf(thing.picture) } as CSSProperties} onClick={(e) => open(key, e.currentTarget)}>
          <Copy key={thing.picture.id} picture={thing.picture} name={sentName(thing)} />
          {thing.picture.kind === "video" && thing.description && <span className="sr">{t("pictures.video")}</span>}
          <Length picture={thing.picture} />
        </button>
      ))}
    </div>
  );
}

// Its code, the set's window and carousel with it, comes when somebody first opens one.
const Large = lazy(() => import("./Large").then((m) => ({ default: m.Large })));

/** It stands after all of the list, maybe far from what was pressed. */
const Failed = () => <div ref={(el) => void el?.scrollIntoView?.({ block: "nearest" })}><Broken /></div>;

type Open = (shots: Shot[], key: string, from: HTMLElement) => void;
/** The large view: how one of some pictures is opened, and what draws it. It keeps what was pressed as it was then, whatever comes in behind it, until it is closed or the page is about something else (`of`). */
export function useLarge(of = ""): [open: Open, shown: ReactNode] {
  const [held, setHeld] = useState<{ shots: Shot[]; start: number } | null>(null), back = useRef<HTMLElement | null>(null);
  useEffect(() => () => setHeld(null), [of]);
  const open = useCallback<Open>((shots, key, from) => { back.current = from; setHeld({ shots, start: Math.max(0, shots.findIndex((s) => s.key === key)) }); }, []);
  return [open, held && <CatchBoundary getResetKey={() => held.shots[held.start]!.key} errorComponent={Failed}><Suspense fallback={null}><Large {...held} back={back} close={() => setHeld(null)} /></Suspense></CatchBoundary>];
}
