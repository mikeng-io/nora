import { Mic, Paperclip, RotateCw, Square, X } from "lucide-react";
import { useEffect, useRef } from "react";
import { size } from "../documents/files";
import { t, type MessageKey } from "../i18n";
import { useNow } from "../now";
import { bringAgain, bringFiles, leftOut, pictured, soundOf, standing, thumbOf, trying, tryNow, useLimits, type Limits } from "./files";
import { calledAs, Face } from "./LineFiles";
import { Sound } from "./Sound";
import { takeOff, unsent } from "./unsent";
import { canRecord, spelt, voice } from "./voice";

const SAYS: Record<Exclude<ReturnType<typeof standing>, "held">, MessageKey> = {
  coming: "talk.file.coming", trying: "talk.file.trying", elsewhere: "talk.file.elsewhere", old: "talk.file.old",
  large: "talk.file.large", unread: "talk.file.unread", empty: "talk.file.empty", refused: "talk.file.refused", broken: "talk.file.broken",
};

/** The files that go with the words being typed, in their order: how it stands with each, and why one cannot go. */
export function Tray() {
  const { files } = unsent.use(), limits = useLimits(), over = leftOut.use();
  trying.use();
  pictured.use();
  useNow();
  const list = useRef<HTMLUListElement>(null), many = useRef(files.length);
  useEffect(() => { if (files.length > many.current) list.current!.scrollTop = list.current!.scrollHeight; many.current = files.length; }, [files.length]);
  // One that cannot go is never out of sight, for nothing goes before it is dealt with.
  const bad = files.filter((f) => !["held", "coming", "trying"].includes(standing(f))).map((f) => f.key).join();
  useEffect(() => { if (bad) [...list.current?.querySelectorAll("[data-how=bad]") ?? []].at(-1)?.scrollIntoView({ block: "nearest" }); }, [bad]);
  if (!files.length && !over.length) return null;
  return (
    <div className="chosen">
      {files.length > 0 && (
        <ul ref={list} aria-label={t("talk.files")}>
          {files.map((file) => {
            const how = standing(file), name = calledAs(file), sound = file.voice && soundOf(file.key);
            const bad = how !== "held" && how !== "coming" && how !== "trying";
            return (
              <li key={file.key} data-how={bad ? "bad" : how} data-seen={(!bad && !!thumbOf(file.key)) || undefined} title={name}>
                <Face file={file} />
                <span>
                  <b dir="auto">{name}</b>
                  {sound && !bad ? <Sound url={sound} name={name} />
                    : <small role={bad ? "alert" : undefined}>{how === "held" ? size(file.size) : t(SAYS[how], { most: limits ? size(limits.size) : "" })}</small>}
                </span>
                {(how === "broken" || how === "trying") && <button type="button" className="ib" onClick={() => (how === "broken" ? bringAgain(file.key) : tryNow())} aria-label={t("talk.file.again", { name })}><RotateCw className="i" aria-hidden="true" /></button>}
                <button type="button" className="ib" onClick={() => takeOff(file.key)} aria-label={t("talk.file.off", { name })}><X className="i" aria-hidden="true" /></button>
              </li>
            );
          })}
        </ul>
      )}
      {limits && files.length > limits.count && <p className="small danger" role="alert">{t("talk.file.tooMany", { most: limits.count })}</p>}
      {over.length > 0 && (
        <p className="small danger" role="alert">
          <span>{t("talk.file.leftOut", { names: over.map((name) => name || t("talk.voice")).join(t("join.list")) })}</span>
          <button type="button" className="ib" onClick={() => leftOut.set([])} aria-label={t("block.shut")}><X className="i" aria-hidden="true" /></button>
        </p>
      )}
    </div>
  );
}

/** Opens the device's own way to choose files. */
export function Clip({ limits }: { limits: Limits }) {
  const box = useRef<HTMLInputElement>(null);
  return (
    <>
      <button type="button" className="ib" onClick={() => box.current!.click()} aria-label={t("talk.attach")} title={t("talk.attach")}><Paperclip className="i" aria-hidden="true" /></button>
      <input ref={box} type="file" multiple hidden accept={limits.media_types?.join(",")} onChange={(e) => { bringFiles([...e.target.files!], limits); e.target.value = ""; document.getElementById("say")?.focus({ preventScroll: true }); }} />
    </>
  );
}

/** Begins a voice note, and ends it: then it stands beside the words, to be heard, sent or taken off. */
export function Speak({ limits }: { limits: Limits }) {
  const { on } = voice.use(), { files } = unsent.use();
  if (!canRecord() || (!on && files.length >= limits.count)) return null;
  const stop = () => {
    voice.stop();
    // With the last file there can be, this button goes.
    if (files.length + 1 >= limits.count) document.getElementById("say")?.focus({ preventScroll: true });
  };
  return (
    <button type="button" className="ib" data-on={on || undefined} onClick={() => (on ? stop() : void voice.start(limits))} aria-label={t(on ? "talk.voiceStop" : "talk.voiceStart")} title={t(on ? "talk.voiceStop" : "talk.voiceStart")}>
      {on ? <Square className="i" aria-hidden="true" /> : <Mic className="i" aria-hidden="true" />}
    </button>
  );
}

/** That the microphone is on and for how long, or why it is not. */
export function Speaking() {
  const { on, seconds, why } = voice.use();
  useEffect(() => () => voice.stop(), []);
  if (!on && !why) return null;
  return (
    <div className="ctx speaking" data-on={on || undefined}>
      {on && <i aria-hidden="true" />}
      <span role={on ? undefined : "alert"}>{on ? t("talk.voiceOn", { time: spelt(seconds) }) : t(why!)}</span>
      <button type="button" className="ib" onClick={() => voice.drop()} aria-label={t(on ? "talk.voiceDrop" : "block.shut")}><X className="i" aria-hidden="true" /></button>
      <span className="sr" role="status">{on && t("talk.voiceBegun")}</span>
    </div>
  );
}
