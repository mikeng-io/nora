import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, Download, ExternalLink } from "lucide-react";
import { useState } from "react";
import { SignedOut, Unavailable, type Schemas } from "../api/client";
import { blobUrl } from "../api/pictures";
import { q } from "../api/queries";
import { t } from "../i18n";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { age } from "../time";
import { dotted, isShown, KIND, kindOf, opensAlone, size } from "./files";

/** One file that Nora made, at the address she gave for it. */
export default function FilePage({ id }: { id: string }) {
  const file = useQuery(q.file(id)), f = file.data?.payload;
  return (
    <div className="in wide read">
      <Link to="/documents" search={{ tab: "files" }} className="back" viewTransition><ChevronLeft className="i" aria-hidden="true" />{t("files.tab")}</Link>
      <ReadNotice error={file.error} what={t("read.file")} shownAt={file.data ? file.dataUpdatedAt : undefined} />
      {file.isPending && <Waiting what={t("read.file")} like="page" many={1} />}
      {file.data?.outcome === "nothing_found" && <NotThere>{t("file.notThere")}</NotThere>}
      {f && <Opened key={f.blob.key} file={f} />}
    </div>
  );
}

function Opened({ file: f }: { file: Schemas["ExportDetail"] }) {
  const kind = kindOf(f.media_type), { icon: Icon, name } = KIND[kind];
  const url = blobUrl(f.blob.key), shown = isShown(f.media_type);
  const [losses, setLosses] = useState(0), lost = () => setLosses((n) => n + 1);
  // What shows a picture or plays a sound never says why it could not, and a download tells the page nothing, so it is asked whether the bytes are there.
  const held = useQuery({ queryKey: ["file-bytes", f.blob.key], enabled: url !== null && (!shown || losses > 0), gcTime: 0, queryFn: ({ signal }) => isThere(url!, signal) });
  // If they are, it is tried once more, and no more than that.
  const failed = losses > 1 || (losses === 1 && !held.data);
  const gone = held.data === false, when = age(f.created_at);
  return (
    <article className="onefile" data-shown={(shown && !gone) || undefined}>
      <header>
        <span className="tile"><Icon className="i" aria-hidden="true" /></span>
        <div>
          <h1 dir="auto">{f.title}</h1>
          <p className="soft">{dotted([t(name), size(f.size)])}</p>
          <p className="soft">{f.room?.name ? t("file.madeFor", { room: f.room.name, when }) : t("file.made", { when })}{f.revised && t("join.sentences") + t("file.revised")}</p>
        </div>
        {url && !gone && <div className="does">
          {!failed && opensAlone(f.media_type) && <a className="b" href={url} target="_blank" rel="noreferrer"><ExternalLink className="i" aria-hidden="true" />{t("file.open")}</a>}
          <a className="b pri" href={url} download={f.title}><Download className="i" aria-hidden="true" />{t("file.download")}</a>
        </div>}
      </header>
      <ReadNotice error={held.error} what={t("read.file")} />
      {gone ? <NotThere>{t("file.notThere")}</NotThere>
        : !url || !shown ? <p className="small soft">{t("file.onlyKept")}</p>
        : failed ? held.data && <p className="soft" role="status">{t("file.failed")}</p>
        : kind === "picture" ? <img src={url} alt={f.title} onError={lost} />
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
