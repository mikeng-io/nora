import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import type { Schemas } from "../api/client";
import { blobUrl } from "../api/pictures";
import { swiped } from "../documents/slides";
import { Brand } from "../gate/Brand";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { pictureQuery, type Choosing, type Item } from "./data";
import { Frames, OfFace, useFaces } from "./Faces";
import { Back, cameFrom, postOf, useDescribed } from "./Tile";

type Whole = Schemas["MediaDetail"];
type Given = { id: string; /** As the wall has it, so that something is there at once. */ item: Item | undefined; search: Choosing; before: string | undefined; after: string | undefined; go: (id: string) => void; leave: () => void; /** Lets go of what somebody looked for. */ afresh: () => void };

/** One picture over the whole page, with what is known of it. */
export function Look({ id, item, search, before, after, go, leave, afresh }: Given) {
  const read = useQuery(pictureQuery(id)), whole = read.data?.payload, gone = !!read.data && !whole;
  // One that is not there for them is not shown from what the wall still had of it.
  const i = gone ? undefined : whole ?? item;
  // A browser is not sent every kind of file.
  const full: Whole["full"] | null | undefined = whole?.full, names = useNames(), roomName = useRoomName(), described = useDescribed(), from = i && cameFrom(i, names, roomName), post = i && postOf(i);
  const { marks, note } = useFaces(whole), [held, setHeld] = useState<{ of: string; face: string }>(), face = held?.of === id ? held.face : undefined;
  const box = useRef<HTMLDialogElement>(null), out = useRef<HTMLButtonElement>(null), touch = useRef<[number, number] | null>(null);
  useLayoutEffect(() => { const el = box.current!; el.showModal(); out.current!.focus(); return () => el.close(); }, []);
  // What had the focus may go with its picture or its face, and the arrows work only from in here.
  useLayoutEffect(() => { if (document.activeElement === document.body) box.current!.focus(); });
  // The page behind stands still.
  useEffect(() => { const was = document.documentElement.style.overflow; document.documentElement.style.overflow = "hidden"; return () => { document.documentElement.style.overflow = was; }; }, []);
  return (
    <dialog
      ref={box} tabIndex={-1} className="look" aria-label={i ? described(i) : t("pictures.picture")} onCancel={(e) => { e.preventDefault(); leave(); }}
      onKeyDown={(e) => {
        const to = { ArrowLeft: before, ArrowRight: after }[e.key];
        if (!to || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || (e.target as Element).closest("video")) return;
        e.preventDefault();
        go(to);
      }}
      onTouchStart={(e) => { touch.current = e.touches.length > 1 || (e.target as Element).closest("video") ? null : [e.touches[0]!.clientX, e.touches[0]!.clientY]; }}
      onTouchEnd={(e) => { const at = e.changedTouches[0]!, by = touch.current && swiped(at.clientX - touch.current[0], at.clientY - touch.current[1]), to = by === 1 ? after : by === -1 ? before : undefined; touch.current = null; if (to) go(to); }}
    >
      <figure data-none={gone || !!read.error || undefined}>{i && <Shown key={id} item={i} whole={full ? blobUrl(full.key) : null} alt={whole?.reading ?? described(i)} faces={<Frames marks={marks} picked={face} pick={(one) => setHeld({ of: id, face: one })} />} />}</figure>
      {/* The arrows change what is shown and nothing else, which has to be heard as well. */}
      <p className="sr" role="status">{i && described(i)}</p>
      <div className="known">
        <div className="lookbar">
          <button type="button" className="ib" aria-disabled={!before} onClick={() => before && go(before)} aria-label={t("pictures.previous")}><ChevronLeft className="i" aria-hidden="true" /></button>
          <button type="button" className="ib" aria-disabled={!after} onClick={() => after && go(after)} aria-label={t("pictures.next")}><ChevronRight className="i" aria-hidden="true" /></button>
          <span className="sp" />
          <button ref={out} type="button" className="ib" onClick={leave} aria-label={t("pictures.close")}><X className="i" aria-hidden="true" /></button>
        </div>
        <ReadNotice error={read.error} what={t("read.picture")} />
        {gone && <NotThere>{t("pictures.notThere")}</NotThere>}
        {i && (
          <>
            <p className="whose">{post && <Brand of={post.network} />}<span>{from}<span className="small soft">{clock(i.shared_at)}</span></span></p>
            {whole && !full && <p className="soft">{t(whole.withheld === "may_tell_where" ? "pictures.mayTell" : "pictures.unshown")}</p>}
            {whole?.caption && <p className="says" dir="auto">{whole.caption}</p>}
            {i.people.length > 0 && (
              <section>
                <h3>{t("pictures.named")}</h3>
                <div className="quickopts">{i.people.map((p) => <Link key={p.id} className="chip who1" to="/pictures" search={{ ...(search.unit && { unit: search.unit }), person: p.id }} onClick={afresh} aria-label={t("pictures.allOf", { name: names([p], true) })}><Avatar person={p} />{names([p])}</Link>)}</div>
              </section>
            )}
            {note && <p className="small soft" role="status">{t(note)}</p>}
            {whole && <OfFace key={id} picture={id} people={whole.people} marks={marks} picked={face} framed={whole.kind === "picture" && !!(full || whole.small)} />}
            {whole?.reading && <section><h3>{t("pictures.sees")}</h3><p dir="auto">{whole.reading}</p></section>}
          </>
        )}
        {read.isPending && <Waiting what={t("read.picture")} like="words" many={3} />}
      </div>
    </dialog>
  );
}

/** The picture itself. Until all of it has come its small copy stands in its place, or its back where there is none. */
function Shown({ item: i, whole, alt, faces }: { item: Item; whole: string | null; alt: string; faces: ReactNode }) {
  const [there, setThere] = useState(false), [size, setSize] = useState(i.width && i.height ? i.width / i.height : null), small = i.small && blobUrl(i.small.key);
  const came = (wide: number, high: number) => { setThere(true); if (wide && high) setSize(wide / high); }, shape = { "--r": size ?? 0.8 } as CSSProperties;
  if (i.kind === "video" && whole) return <video className="shown" controls playsInline preload="metadata" src={whole} poster={small ?? undefined} style={shape} aria-label={alt} onLoadedMetadata={(e) => came(e.currentTarget.videoWidth, e.currentTarget.videoHeight)} />;
  return (
    <div className="shown" data-back={(!small && !there) || undefined} style={shape}>
      {small ? <img src={small} alt={there ? "" : alt} /> : !there && <Back item={i} />}
      {whole && <img src={whole} alt={alt} data-whole={there ? "there" : ""} onLoad={(e) => came(e.currentTarget.naturalWidth, e.currentTarget.naturalHeight)} />}
      {/* Their places are parts of the picture, so its shape has to be known. */}
      {size !== null && (there || small) && faces}
    </div>
  );
}
