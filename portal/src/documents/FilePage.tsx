import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronLeft, Download, ExternalLink } from "lucide-react";
import { useEffect, useState } from "react";
import { SignedOut, Unavailable, type Schemas } from "../api/client";
import { sampled } from "../api/demo";
import { blobUrl } from "../api/pictures";
import { q } from "../api/queries";
import { t } from "../i18n";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { age } from "../time";
import { dotted, isShown, KIND, kindOf, size } from "./files";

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
  const { icon: Icon, name } = KIND[kindOf(f.media_type)];
  const url = blobUrl(f.blob.key), pdf = usePdf(f, url);
  // The browser would not open what the sample gives as its address.
  const opens = pdf.src ?? (!sampled && isShown(f.media_type) && kindOf(f.media_type) !== "pdf" ? url : null);
  return (
    <article className="onefile">
      <header>
        <span className="tile"><Icon className="i" aria-hidden="true" /></span>
        <div>
          <h1 dir="auto">{f.title}</h1>
          <p className="soft">{dotted([t(name), size(f.size), f.room, age(f.created_at), f.revised && t("file.revised")])}</p>
        </div>
        {url && !pdf.gone && <div className="does">
          {opens && <a className="b" href={opens} target="_blank" rel="noreferrer"><ExternalLink className="i" aria-hidden="true" />{t("file.open")}</a>}
          <a className="b pri" href={url} download={f.title}><Download className="i" aria-hidden="true" />{t("file.download")}</a>
        </div>}
      </header>
      <ReadNotice error={pdf.error} what={t("read.file")} />
      {pdf.waits && <Waiting what={t("read.file")} like="words" many={6} />}
      {pdf.gone ? <NotThere>{t("file.notThere")}</NotThere> : <Inside file={f} url={pdf.src ?? url} pdf={!!pdf.src} />}
    </article>
  );
}

/** What the file holds, where a browser shows that without running anything of it. */
function Inside({ file: f, url, pdf }: { file: Schemas["ExportDetail"]; url: string | null; pdf: boolean }) {
  const [failed, setFailed] = useState(false), lost = () => setFailed(true);
  const kind = isShown(f.media_type) ? kindOf(f.media_type) : null;
  if (kind === "pdf" && navigator.pdfViewerEnabled) return pdf && url ? <iframe className="within" src={`${url}#navpanes=0&view=FitH`} title={f.title} /> : null;
  if (!url || !kind || kind === "pdf") return <p className="soft">{t("file.onlyKept")}</p>;
  if (failed) return <p className="soft" role="status">{t("file.failed")}</p>;
  if (kind === "picture") return <img src={url} alt={f.title} onError={lost} />;
  return kind === "sound" ? <audio src={url} controls preload="metadata" onError={lost} /> : <video src={url} controls playsInline preload="metadata" onError={lost} />;
}

/** The bytes of a PDF, under an address of this page's own: Nora's own one only ever gives it to keep. */
function usePdf({ media_type, blob }: Schemas["ExportDetail"], url: string | null) {
  const wanted = media_type === "application/pdf" && url !== null && navigator.pdfViewerEnabled;
  const { data, error, isLoading } = useQuery({
    queryKey: ["file-bytes", blob.key], enabled: wanted, staleTime: Infinity, gcTime: 0,
    queryFn: async ({ signal }) => {
      const answer = await fetch(url!, { signal }).catch(() => { throw new Unavailable(); });
      if (answer.status === 401) throw new SignedOut();
      if (answer.status === 404) return { bytes: null };
      if (!answer.ok) throw new Unavailable();
      return { bytes: await answer.arrayBuffer() };
    },
  });
  const [src, setSrc] = useState<string>();
  const bytes = data?.bytes;
  useEffect(() => {
    if (!bytes) return;
    // Named a PDF here, so that nothing in it is ever taken for a page.
    const own = URL.createObjectURL(new Blob([bytes], { type: "application/pdf" }));
    setSrc(own);
    return () => { URL.revokeObjectURL(own); setSrc(undefined); };
  }, [bytes]);
  return { src, error, waits: isLoading, gone: data?.bytes === null };
}
