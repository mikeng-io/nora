import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, Download, ExternalLink } from "lucide-react";
import { useEffect, useState } from "react";
import { cn } from "cn";
import { buttonVariants } from "@portal/ui/button";
import { SignedOut, Unavailable } from "../api/client";
import { blobUrl } from "../api/pictures";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { age } from "../time";
import { dotted, isShown, KIND, kindOf, NOBODY, opensAlone, size } from "./files";

/** What the page needs to know of a file, whoever it is from. `name` is null when it has none that may be shown. */
type Held = { key: string; name: string | null; type: string; size: number; about: string };

/** One file: one that Nora made, at the address she gave for it, or one that somebody `sent` in a room. */
export default function FilePage({ id, sent = false }: { id: string; sent?: boolean }) {
  return sent ? <Sent id={id} /> : <Made id={id} />;
}

function Made({ id }: { id: string }) {
  const file = useQuery(q.file(id)), f = file.data?.payload, roomName = useRoomName(), when = f && age(f.created_at);
  return <One file={file} held={f && { key: f.blob.key, name: f.title, type: f.media_type, size: f.size, about: (f.room?.name ? t("file.madeFor", { room: roomName(f.room), when: when! }) : t("file.made", { when: when! })) + (f.revised ? t("join.sentences") + t("file.revised") : "") }} />;
}

function Sent({ id }: { id: string }) {
  const file = useQuery(q.attachment(id)), f = file.data?.payload, names = useNames(), roomName = useRoomName();
  const room = f?.source.kind === "room" ? f.source.room : null;
  const by = f && { name: names([f.sent_by ?? NOBODY], true), when: age(f.sent_at) };
  return <One file={file} room={room?.id} again={() => void file.refetch()} held={f && { key: f.blob.key, name: f.name, type: f.blob.media_type, size: f.blob.size, about: room ? t("file.sentIn", { ...by!, room: roomName(room, true) }) : t("file.sent", by!) }} />;
}

function One({ file, held, room, again }: { file: Pick<UseQueryResult<{ outcome: string }>, "data" | "error" | "isPending" | "dataUpdatedAt">; held: Held | null | undefined; room?: string | undefined; again?: () => void }) {
  return (
    <div className="in wide read">
      <Link to="/documents" search={{ tab: "files", ...(room && { room }) }} className="back" viewTransition><ChevronLeft className="i" aria-hidden="true" />{t("files.tab")}</Link>
      <ReadNotice error={file.error} what={t("read.file")} shownAt={file.data ? file.dataUpdatedAt : undefined} />
      {file.isPending && <Waiting what={t("read.file")} like="page" many={1} />}
      {file.data?.outcome === "nothing_found" && <NotThere>{t("file.notThere")}</NotThere>}
      {held && <Opened key={held.key} file={held} again={again} />}
    </div>
  );
}

/** `again` asks once more for a file that somebody sent: its bytes may be kept back while it is still listed. */
function Opened({ file: f, again }: { file: Held; again?: (() => void) | undefined }) {
  const kind = kindOf(f.type), { icon: Icon, name } = KIND[kind], title = f.name ?? t("file.unnamed");
  const url = blobUrl(f.key), shown = isShown(f.type);
  const [losses, setLosses] = useState(0), lost = () => setLosses((n) => n + 1);
  // What shows a picture or plays a sound never says why it could not, and a download tells the page nothing, so it is asked whether the bytes are there.
  const held = useQuery({ queryKey: ["file-bytes", f.key], enabled: url !== null && (!shown || losses > 0), gcTime: 0, queryFn: ({ signal }) => isThere(url!, signal) });
  // If they are, it is tried once more, and no more than that.
  const failed = losses > 1 || (losses === 1 && !held.data);
  const gone = held.data === false;
  useEffect(() => { if (gone) again?.(); }, [gone]);
  return (
    <article className="onefile" data-shown={(shown && !gone) || undefined}>
      <header>
        <span className="tile"><Icon className="i" aria-hidden="true" /></span>
        <div>
          <h1 dir="auto">{title}</h1>
          <p className="soft">{dotted([t(name), size(f.size)])}</p>
          <p className="soft">{f.about}</p>
        </div>
        {url && !gone && <div className="does">
          {!failed && opensAlone(f.type) && <a data-slot="button" className={cn(buttonVariants({ variant: "outline" }))} href={url} target="_blank" rel="noreferrer"><ExternalLink aria-hidden="true" />{t("file.open")}</a>}
          <a data-slot="button" className={cn(buttonVariants())} href={url} download={f.name ?? ""}><Download aria-hidden="true" />{t("file.download")}</a>
        </div>}
      </header>
      <ReadNotice error={held.error} what={t("read.file")} />
      {gone ? <NotThere>{t(again ? "file.notGiven" : "file.notThere")}</NotThere>
        : !url || !shown ? <p className="small soft">{t("file.onlyKept")}</p>
        : failed ? held.data && <p className="soft" role="status">{t("file.failed")}</p>
        : kind === "picture" ? <img src={url} alt={title} onError={lost} />
        : kind === "sound" ? <audio src={url} controls preload="metadata" onError={lost} />
        : <video src={url} controls playsInline preload="metadata" onError={lost} />}
    </article>
  );
}

/** Whether Nora still has the bytes, by the first of them. */
async function isThere(url: string, signal: AbortSignal): Promise<boolean> {
  const { status } = await fetch(url, { signal, headers: { Range: "bytes=0-0" } }).catch(() => { throw new Unavailable(); });
  if (status === 401) throw new SignedOut();
  if (status !== 404 && status >= 400) throw new Unavailable();
  return status !== 404;
}
