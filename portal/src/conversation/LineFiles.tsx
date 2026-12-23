import { Download, Mic } from "lucide-react";
import { useMemo, useState } from "react";
import type { Carried, LineFile } from "../api/messages";
import { blobUrl } from "../api/pictures";
import { Pictures } from "../blocks/Pictures";
import { Reading } from "../blocks/shared";
import { KIND, kindOf, size } from "../documents/files";
import { t } from "../i18n";
import { pictured, soundOf, thumbOf } from "./files";
import { Sound } from "./Sound";

export const calledAs = ({ name, voice }: Pick<Carried, "name" | "voice">) => name ?? t(voice ? "talk.voice" : "file.other");

/** The files of a line, in the order they were sent; pictures that follow each other stand together. */
export function LineFiles({ of }: { of: LineFile[] }) {
  const runs = useMemo(() => of.reduce<LineFile[][]>((all, file) => {
    const last = all.at(-1);
    if (last && file.kind === "image" && last[0]!.kind === "image") last.push(file); else all.push([file]);
    return all;
  }, []), [of]);
  return (
    <div className="linefiles" data-aui-quote-selectable="false">
      {runs.map((run) => (run[0]!.kind === "image" ? <Shown key={run[0]!.id} of={run} /> : <One key={run[0]!.id} file={run[0]!} />))}
    </div>
  );
}

function Shown({ of }: { of: LineFile[] }) {
  const read = useMemo(() => ({ id: null, blobs: of.map((f) => f.blob) }), [of]);
  return <Reading value={read}><Pictures props={{ items: of.map((f) => ({ media: f.blob.hash, alt: f.name ?? t("file.picture") })) }} /></Reading>;
}

/** Played here, or else given to keep: a browser runs nothing that somebody sent. */
function One({ file: { kind, name, blob } }: { file: LineFile }) {
  const [lost, setLost] = useState(false), url = blobUrl(blob.key);
  const called = calledAs({ name, voice: kind === "voice" });
  if (url && !lost && (kind === "voice" || kind === "audio")) return <div className="heard">{name && <span className="small cut">{name}</span>}<Sound url={url} name={called} onLost={() => setLost(true)} /></div>;
  if (url && !lost && kind === "video") return <video src={url} controls playsInline preload="metadata" aria-label={called} style={blob.width && blob.height ? { aspectRatio: `${blob.width} / ${blob.height}` } : undefined} onError={() => setLost(true)} />;
  const { icon: Icon } = KIND[kindOf(blob.media_type)];
  const what = <><span className="tile"><Icon className="i" aria-hidden="true" /></span><span><b dir="auto">{called}</b><small>{size(blob.size)}{lost && ` · ${t("talk.notPlayed")}`}</small></span></>;
  return url ? <a className="filed" href={url} download={name ?? ""} aria-label={t("talk.keepFile", { name: called })}>{what}<Download className="i" aria-hidden="true" /></a> : <div className="filed">{what}</div>;
}

/** A small picture of a file that this page sends, once it is made, or the mark of its kind. */
export function Face({ file }: { file: Carried }) {
  const thumb = thumbOf(file.key), { icon: Icon } = KIND[kindOf(file.type)];
  return thumb ? <img className="tile" src={thumb} alt="" /> : <span className="tile">{file.voice ? <Mic className="i" aria-hidden="true" /> : <Icon className="i" aria-hidden="true" />}</span>;
}

/** The files of a message that is on its way, until Nora's own answer shows them. */
export function Going({ of }: { of: Carried[] }) {
  pictured.use();
  return (
    <div className="linefiles" data-aui-quote-selectable="false">
      {of.map((file) => {
        const sound = file.voice && soundOf(file.key);
        return sound ? <div key={file.key} className="heard"><Sound url={sound} name={calledAs(file)} /></div>
          : <div key={file.key} className="filed"><Face file={file} /><span><b dir="auto">{calledAs(file)}</b><small>{size(file.size)}</small></span></div>;
      })}
    </div>
  );
}
