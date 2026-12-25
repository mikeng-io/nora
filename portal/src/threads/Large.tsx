// A picture or a video of a message, opened large over the page, with the others that stand with it.
import { useQuery } from "@tanstack/react-query";
import { Carousel, CarouselContent, CarouselItem, CarouselNext, CarouselPrevious, type CarouselApi } from "@portal/ui/carousel";
import { Button } from "@portal/ui/button";
import { Dialog, DialogClose, DialogContent, DialogTitle } from "@portal/ui/dialog";
import { X } from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type RefObject } from "react";
import { blobUrl } from "../api/pictures";
import { t } from "../i18n";
import { pictureQuery } from "../pictures/data";
import { useNames } from "../shell/people";
import { still } from "../thread/pace";
import { clock } from "../time";
import { Where } from "./Facts";
import { ReadNotice } from "./ReadNotice";
import { Copy, Length, sentName, type Shot } from "./sent";

type Given = { shots: Shot[]; start: number; /** What was pressed, which the keyboard goes back to. */ back: RefObject<HTMLElement | null>; close: () => void };

export function Large({ shots, start, back, close }: Given) {
  const [open, setOpen] = useState(true), [api, setApi] = useState<CarouselApi>(), [at, setAt] = useState(start);
  const names = useNames(), out = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!api) return;
    const look = () => setAt(api.selectedScrollSnap());
    api.on("select", look);
    return () => void api.off("select", look);
  }, [api]);
  const shot = shots[at] ?? shots[0]!, { by, room, at: when } = shot, many = shots.length > 1;
  // The set's own would take the arrows from a video, which seeks with them.
  const turn = (e: KeyboardEvent) => {
    const to = { ArrowLeft: api?.scrollPrev, ArrowRight: api?.scrollNext }[e.key];
    if (!to || (e.target as Element).closest("video")) return;
    e.preventDefault();
    to();
  };
  return (
    <Dialog open={open} onOpenChange={setOpen} onOpenChangeComplete={(is) => { if (!is) close(); }}>
      {/* What is pressed in here is not for the page that it lies over. */}
      <DialogContent className="viewer" showCloseButton={false} initialFocus={out} finalFocus={back} onKeyDownCapture={turn} onKeyDown={(e) => e.stopPropagation()}>
        {/* The set listens for the arrows in here alone, and the hand may be on the words below. */}
        <Carousel opts={{ startIndex: start, duration: still() ? 0 : 22, watchDrag: (_, e) => !(e.target as Element).closest("video") }} setApi={setApi} onKeyDownCapture={() => {}}>
          <div className="viewer-bar">
            {many && <CarouselPrevious aria-label={t("block.previous")} focusableWhenDisabled />}
            {many && <CarouselNext aria-label={t("block.next")} focusableWhenDisabled />}
            <span className="sp" />
            <DialogClose ref={out} render={<Button variant="ghost" size="icon" />} aria-label={t("pictures.close")}><X aria-hidden="true" /></DialogClose>
          </div>
          <CarouselContent>
            {shots.map((s, i) => <CarouselItem key={s.key}>{Math.abs(i - at) <= 1 && <Whole shot={s} current={i === at && open} />}</CarouselItem>)}
          </CarouselContent>
        </Carousel>
        <DialogTitle className="sr">{sentName(shot.thing)}</DialogTitle>
        {/* The arrows change what is shown and nothing else, which has to be heard as well. */}
        {many && <p className="sr" role="status">{sentName(shot.thing)}</p>}
        <p className="viewer-from small soft">
          <b>{by === "nora" ? "Nora" : by ? names([by]) : t("graph.somebody")}</b>
          {room && <Where room={room} />}
          {when && <time dateTime={when}>{clock(when)}</time>}
        </p>
        <Reading key={shot.key} shot={shot} />
      </DialogContent>
    </Dialog>
  );
}

/** What Nora says it shows. */
function Reading({ shot: { thing } }: { shot: Shot }) {
  const read = useQuery(pictureQuery(thing.picture.id)), says = read.data?.payload?.reading ?? thing.description;
  return (
    <>
      <ReadNotice error={read.error} what={t("read.picture")} />
      {says && <section className="viewer-says"><h3>{t("pictures.sees")}</h3><p dir="auto">{says}</p></section>}
    </>
  );
}

/** The picture itself. Until all of it has come its small copy stands in its place. */
function Whole({ shot: { thing }, current }: { shot: Shot; current: boolean }) {
  const { picture } = thing, name = sentName(thing);
  // Only the one that is looked at is asked for; one that was read is kept.
  const read = useQuery({ ...pictureQuery(picture.id), enabled: current });
  const whole = read.data?.payload, full = whole?.full ? blobUrl(whole.full.key) : null, small = picture.small && blobUrl(picture.small.key);
  const [there, setThere] = useState(false), [broke, setBroke] = useState(false);
  // Its own shape, so that its place is there before it is and what is written on it lies on it.
  const shape = { "--r": picture.width && picture.height ? picture.width / picture.height : 0.8 } as CSSProperties;
  if (picture.kind === "video" && full && current) return <div className="viewer-stage" style={shape}><video controls playsInline preload="metadata" src={full} poster={small ?? undefined} aria-label={name} /></div>;
  return (
    <>
      <div className="viewer-stage" style={shape}>
        <Copy picture={picture} name={there ? "" : name} />
        {picture.kind === "picture" && full && !broke && <img src={full} alt={there ? name : ""} data-there={there || undefined} onLoad={() => setThere(true)} onError={() => setBroke(true)} />}
        <Length picture={picture} />
      </div>
      {broke && <p className="soft" role="status">{t("pictures.wholeLost")}</p>}
      {whole && !full && <p className="soft">{t(whole.withheld === "may_tell_where" ? "pictures.mayTell" : "pictures.unshown")}</p>}
      {read.data && !whole && <p className="soft">{t("pictures.gone")}</p>}
    </>
  );
}
