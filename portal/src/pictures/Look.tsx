import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { blobUrl } from "../api/pictures";
import { swiped } from "../documents/slides";
import { Brand } from "../gate/Brand";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { pictureQuery, type Choosing, type Item } from "./data";
import { cameFrom, useDescribed } from "./Tile";

type Given = { id: string; /** As the wall has it, so that something is there at once. */ item: Item | undefined; search: Choosing; before: string | undefined; after: string | undefined; go: (id: string) => void; leave: () => void };

/** One picture over the whole page, with what is known of it. */
export function Look({ id, item, search, before, after, go, leave }: Given) {
  const read = useQuery(pictureQuery(id)), whole = read.data?.payload, i = whole ?? item;
  const names = useNames(), described = useDescribed();
  const box = useRef<HTMLDialogElement>(null), out = useRef<HTMLButtonElement>(null), touch = useRef<[number, number] | null>(null);
  useLayoutEffect(() => { const el = box.current!; el.showModal(); out.current!.focus(); return () => el.close(); }, []);
  // The page behind stands still.
  useEffect(() => { const was = document.documentElement.style.overflow; document.documentElement.style.overflow = "hidden"; return () => { document.documentElement.style.overflow = was; }; }, []);
  return (
    <dialog
      ref={box} className="look" aria-label={i ? described(i) : t("pictures.picture")} onCancel={(e) => { e.preventDefault(); leave(); }}
      onKeyDown={(e) => {
        const to = { ArrowLeft: before, ArrowRight: after }[e.key];
        if (!to || (e.target as Element).closest("video")) return;
        e.preventDefault();
        go(to);
      }}
      onTouchStart={(e) => { touch.current = e.touches.length > 1 || (e.target as Element).closest("video") ? null : [e.touches[0]!.clientX, e.touches[0]!.clientY]; }}
      onTouchEnd={(e) => { const at = e.changedTouches[0]!, by = touch.current && swiped(at.clientX - touch.current[0], at.clientY - touch.current[1]), to = by === 1 ? after : by === -1 ? before : undefined; touch.current = null; if (to) go(to); }}
    >
      <figure>{i && <Shown key={id} item={i} whole={whole ? blobUrl(whole.full.key) : null} alt={whole?.reading ?? described(i)} />}</figure>
      <div className="known">
        <div className="lookbar">
          <button type="button" className="ib" aria-disabled={!before} onClick={() => before && go(before)} aria-label={t("pictures.previous")}><ChevronLeft className="i" aria-hidden="true" /></button>
          <button type="button" className="ib" aria-disabled={!after} onClick={() => after && go(after)} aria-label={t("pictures.next")}><ChevronRight className="i" aria-hidden="true" /></button>
          <span className="sp" />
          <button ref={out} type="button" className="ib" onClick={leave} aria-label={t("pictures.close")}><X className="i" aria-hidden="true" /></button>
        </div>
        <ReadNotice error={read.error} what={t("read.picture")} />
        {read.data && !whole && <NotThere>{t("pictures.notThere")}</NotThere>}
        {i && !(read.data && !whole) && (
          <>
            <p className="whose"><Brand of={i.source.network} /><span>{cameFrom(i, names)}<span className="small soft">{clock(i.shared_at)}</span></span></p>
            {whole?.caption && <p className="says" dir="auto">{whole.caption}</p>}
            {i.people.length > 0 && (
              <section>
                <h3>{t("pictures.inIt")}</h3>
                <div className="quickopts">{i.people.map((p) => <Link key={p.id} className="chip who1" to="/pictures" search={{ ...(search.unit && { unit: search.unit }), person: p.id }} aria-label={t("pictures.allOf", { name: names([p], true) })}><Avatar person={p} />{names([p])}</Link>)}</div>
              </section>
            )}
            {whole?.reading && <section><h3>{t("pictures.sees")}</h3><p dir="auto">{whole.reading}</p></section>}
          </>
        )}
        {read.isPending && <Waiting what={t("read.picture")} like="words" many={3} />}
      </div>
    </dialog>
  );
}

/** The picture itself. Until all of it has come its small copy stands in its place. */
function Shown({ item: i, whole, alt }: { item: Item; whole: string | null; alt: string }) {
  const [there, setThere] = useState(false), small = i.small && blobUrl(i.small.key), shape = { "--r": i.width && i.height ? i.width / i.height : 0.8 } as CSSProperties;
  if (i.kind === "video") return whole ? <video className="shown" controls playsInline preload="metadata" src={whole} poster={small ?? undefined} style={shape} aria-label={alt} /> : small ? <img className="shown" src={small} alt={alt} style={shape} /> : null;
  return (
    <div className="shown" style={shape}>
      {small && <img src={small} alt={there ? "" : alt} />}
      {whole && <img src={whole} alt={alt} data-there={there || undefined} onLoad={() => setThere(true)} />}
    </div>
  );
}
