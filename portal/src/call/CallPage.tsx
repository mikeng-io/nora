// The page of a call: Nora, what is said, and everything its person can switch. It lies over the whole window and is always night,
// for she is drawn in light (docs/design/appearance/motion.md).
import { Button } from "@portal/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@portal/ui/dialog";
import { Input } from "@portal/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";
import { Toggle } from "@portal/ui/toggle";
import { ToggleGroup, ToggleGroupItem } from "@portal/ui/toggle-group";
import { Captions, CaptionsOff, Mic, MicOff, PhoneOff, ScanFace, SwitchCamera, UserCheck, Video, VideoOff, Volume2, VolumeOff } from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode, type RefObject } from "react";
import { listed, t, tn, type MessageKey } from "../i18n";
import { onStill, still } from "../thread/pace";
import { asName, askWho, call, choose, hangUp, itIs, kept, OWN, start, stay, thatsMe, turnCamera, turnMic, turnVoice, type Call, type Own, type Refusal } from "./calling";
import { Marks, Readings, Unknown, usePast } from "./Faces";
import { Her } from "./Her";

export default function CallPage({ back }: { /** What was pressed, which the keyboard goes back to. */ back: RefObject<HTMLElement | null> }) {
  const now = call.use(), page = useRef<HTMLDivElement>(null);
  if (!now) return null;
  const before = now.step === "telling" || now.step === "asking";
  return (
    // Only its own key ends a call; before one, Escape goes back as everywhere.
    <Dialog open onOpenChange={(_, { reason }) => { if (before && reason === "escape-key") hangUp(); }}>
      <DialogContent ref={page} className="callpage" data-theme="dark" showCloseButton={false} initialFocus={page} finalFocus={back} tabIndex={-1} onKeyDown={(e) => e.stopPropagation()}>
        <DialogTitle className="sr">{t("call.title")}</DialogTitle>
        {before ? <Before now={now} /> : <During now={now} />}
      </DialogContent>
    </Dialog>
  );
}

const MIC_WHY: Record<Refusal, MessageKey> = { denied: "call.mic.denied", none: "talk.voiceNone", failed: "talk.voiceFailed" };
const CAMERA_WHY: Record<Refusal, MessageKey> = { denied: "call.camera.denied", none: "call.camera.none", failed: "call.camera.failed" };

/** What leaves the house, said once on a device before its person's first call, and what to do where the microphone was refused. */
function Before({ now: { offer, step, refused } }: { now: Call }) {
  const asking = step === "asking";
  return (
    <div className="callbefore">
      <h2>{t("call.before.title")}</h2>
      <p>{t("call.before.voice", { provider: offer.provider })}</p>
      <p>{t("call.before.camera", { provider: offer.provider })}</p>
      <p>{t("call.before.kept")}</p>
      <p>{t("call.before.others")}</p>
      {refused && <p className="callwarn" role="alert">{t(MIC_WHY[refused])}</p>}
      <p className="soft" role="status">{asking && t("call.before.asking")}</p>
      <div className="callrow">
        <Button size="lg" onClick={() => void start()} disabled={asking} focusableWhenDisabled>{t(refused ? "call.before.again" : "call.before.start")}</Button>
        <Button size="lg" variant="ghost" onClick={hangUp}>{t("call.before.not")}</Button>
      </div>
    </div>
  );
}

function During({ now }: { now: Call }) {
  const [own, setOwn] = useState(kept.own), [words, setWords] = useState(kept.words), [nerd, setNerd] = useState(kept.nerd), foot = useRef<HTMLDivElement>(null), corner = useRef<HTMLDivElement>(null);
  const held = useSyncExternalStore(onStill, still), shown = !!now.camera && own;
  // Where she is not heard her words are how she speaks, so they cannot be hidden too.
  const read = words || !now.voice;
  return (
    <div className="calling" data-own={shown || undefined}>
      <div className="callher"><Her key={String(held)} still={held} mood={now.mood} seeking={now.seeking} foot={foot} corner={shown && shown !== "beside" ? corner : null} /></div>
      {now.camera && <Yours ref={corner} camera={now.camera} own={own} view={now.view} faces={now.faces} nerd={nerd} who={now.who} />}
      <div className="callfoot" ref={foot}>
        <Notices now={now} />
        {now.who?.state === "asking" && <Who key={now.who.number} />}
        <p className="callmood" data-mood={now.seeking ? "thinking" : now.mood}>{t(moodOf(now))}</p>
        {read && <Lines said={now.said} />}
        {/* Heard aloud already where her voice is on, so a screen reader says her lines only where it is off. */}
        <p className="sr" aria-live={now.voice ? "off" : "polite"}>{now.said.findLast((l) => l.by === "nora" && l.state !== "open")?.text}</p>
        <div className="callrow callmore">
          {now.camera && (
            <ToggleGroup value={[own]} onValueChange={([next]) => { if (next) { setOwn(next as Own); kept.setOwn(next as Own); } }} aria-label={t("call.own")}>
              {OWN.map((o) => <ToggleGroupItem key={o} value={o}>{t(`call.own.${o}`)}</ToggleGroupItem>)}
            </ToggleGroup>
          )}
          {now.camera && now.offer.knows_faces && (
            // All of it needs room, so turned on it takes the large picture.
            <Toggle variant="outline" pressed={nerd} onPressedChange={(on) => { setNerd(on); kept.setNerd(on); if (on) { setOwn("beside"); kept.setOwn("beside"); } }}><ScanFace aria-hidden="true" />{t("call.nerd")}</Toggle>
          )}
          {now.camera?.turns && <Button variant="outline" onClick={() => void turnCamera(true, !now.camera?.back)}><SwitchCamera aria-hidden="true" />{t(now.camera.back ? "call.camera.toFront" : "call.camera.toBack")}</Button>}
          {now.view?.may_be_you && <Button variant="outline" onClick={thatsMe} disabled={now.me === "looking"} focusableWhenDisabled><UserCheck aria-hidden="true" />{t("face.me")}</Button>}
          {now.outputs.length > 1 && now.voice && (
            <Select value={now.output} onValueChange={(id) => void choose(id as string)} items={now.outputs.map(({ id, name }) => ({ value: id, label: name }))}>
              <SelectTrigger aria-label={t("call.output")}><SelectValue /></SelectTrigger>
              <SelectContent data-theme="dark">{now.outputs.map(({ id, name }) => <SelectItem key={id} value={id}>{name}</SelectItem>)}</SelectContent>
            </Select>
          )}
        </div>
        <div className="callbar" role="group" aria-label={t("call.controls")}>
          <Key on={now.mic} turn={(on) => void turnMic(on)} name="call.mic" marks={[<Mic />, <MicOff />]} />
          <Key on={now.voice} turn={turnVoice} name="call.voice" marks={[<Volume2 />, <VolumeOff />]} />
          <Key on={!!now.camera || now.coming} turn={(on) => void turnCamera(on)} name="call.camera" marks={[<Video />, <VideoOff />]} />
          <Key on={read} turn={(on) => { setWords(on); kept.setWords(on); }} name="call.words" marks={[<Captions />, <CaptionsOff />]} held={!now.voice} />
          <div className="callkey"><Button className="callend" variant="destructive" onClick={hangUp} aria-label={t("call.hangUp")}><PhoneOff aria-hidden="true" /></Button><span aria-hidden="true">{t("call.hangUp")}</span></div>
        </div>
      </div>
    </div>
  );
}

/** One switch: what it is of, and in its mark, its ground and to a screen reader whether it is on. */
function Key({ on, turn, name, marks: [is, not], held }: { on: boolean; turn: (on: boolean) => void; name: "call.mic" | "call.voice" | "call.camera" | "call.words"; marks: [ReactNode, ReactNode]; held?: boolean }) {
  return (
    <div className="callkey">
      <Toggle pressed={on} onPressedChange={turn} disabled={held} aria-label={t(name)} title={t(`${name}.${on ? "on" : "off"}`)}>{on ? is : not}</Toggle>
      <span aria-hidden="true">{t(`${name}.${on ? "on" : "off"}`)}</span>
    </div>
  );
}

function moodOf({ step, mood, seeking, mic }: Call): MessageKey {
  if (step === "calling") return "call.mood.calling";
  if (seeking) return "call.mood.seeking";
  return mood === "awake" && !mic ? "call.mood.micOff" : `call.mood.${mood}`;
}

/** Their own picture, as it is sent: always the same element, for a picture that is taken out of the page stops. That it is sent is said however it is shown. */
function Yours({ ref, camera: { view, back }, own, view: seen, faces, nerd, who }: { ref: RefObject<HTMLDivElement | null>; camera: NonNullable<Call["camera"]>; own: Own; view: Call["view"]; faces: Call["faces"]; nerd: boolean; who: Call["who"] }) {
  const box = useRef<HTMLDivElement>(null), past = usePast(faces), ratio = view.videoWidth / view.videoHeight || 4 / 3;
  const shown = own === "hidden" ? null : faces;
  useEffect(() => { box.current!.append(view); void view.play().catch(() => {}); return () => view.remove(); }, [view]);
  return (
    <div className="callyours" data-own={own} data-back={back || undefined} ref={ref}>
      <div className="callview" aria-hidden={own === "hidden" || undefined}>
        <div ref={box} role="img" aria-label={t("call.view")} />
        {shown && <Marks faces={shown} past={past} back={back} ratio={ratio} nerd={nerd} />}
        {shown && <Unknown faces={shown} back={back} ratio={ratio} asked={who?.number ?? null} />}
      </div>
      {faces && nerd && own === "beside" && <Readings faces={faces} past={past} />}
      <p className="callsends"><i aria-hidden="true" />{t("call.camera.sends")}</p>
      <p className="callseen" role="status">{seen && seenBy(seen)}</p>
      {shown?.faces.some((f) => f.name === null) && <p className="soft">{t("call.who.how")}</p>}
    </div>
  );
}

/** Whom she knows there. That she cannot tell is another thing than that nobody is there. */
export function seenBy({ status, names, others }: NonNullable<Call["view"]>): string {
  if (status !== "ok") return t("call.seen.unavailable");
  return names.length || others ? listed([...names, ...(others ? [tn("call.seen.others", others)] : [])]) : t("call.seen.nobody");
}

/** Who the face is that they pressed. */
function Who() {
  const [name, setName] = useState("");
  return (
    <form className="callwho" onSubmit={(e) => { e.preventDefault(); itIs(name); }}>
      <label htmlFor="call-who">{t("call.who")}</label>
      <Input id="call-who" value={name} maxLength={40} onChange={(e) => setName(asName(e.target.value))} autoComplete="off" autoFocus required />
      <Button type="submit" disabled={!/\p{L}/u.test(name)} focusableWhenDisabled>{t("call.who.say")}</Button>
      <Button type="button" variant="ghost" onClick={() => askWho(null)}>{t("call.before.not")}</Button>
      <p className="soft">{t("call.who.kept")}</p>
    </form>
  );
}

function Notices({ now: { quiet, asked, me, who, micRefused, cameraRefused } }: { now: Call }) {
  const states = Object.values(asked), waits = states.includes("waiting"), last = states.at(-1);
  return (
    <div className="callnotes">
      {quiet !== null && <Quiet until={quiet} />}
      <p role="status">{waits ? t("call.asked.waiting") : last && <span className="callpassing" key={states.length + last}>{t(`call.asked.${last}`)}</span>}</p>
      <p role="status">{me && t(`call.me.${me}`)}</p>
      <p role="status">{who && who.state !== "asking" && t(`call.who.${who.state}`, { name: who.name })}</p>
      {micRefused && <p className="callwarn" role="alert">{t(micRefused === "none" ? "call.mic.gone" : MIC_WHY[micRefused])}</p>}
      {cameraRefused && <p className="callwarn" role="alert">{t(CAMERA_WHY[cameraRefused])}</p>}
    </div>
  );
}

function Quiet({ until }: { until: number }) {
  const left = () => Math.max(0, Math.ceil((until - performance.now()) / 1_000)), [seconds, setSeconds] = useState(left);
  useEffect(() => { setSeconds(left()); const each = setInterval(() => setSeconds(left()), 500); return () => clearInterval(each); }, [until]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="callquiet">
      <span className="sr" role="alert">{t("call.quiet")}</span>
      <span aria-hidden="true">{tn("call.quietIn", seconds)}</span>
      <Button onClick={stay}>{t("call.stay")}</Button>
    </div>
  );
}

/** What each of the two said last. Of a long line its end is in sight, for that is what is being said. */
function Lines({ said }: { said: Call["said"] }) {
  const hers = said.findLast((l) => l.by === "nora"), theirs = said.findLast((l) => l.by === "person");
  return (
    <div className="callwords">
      {said.filter((l) => l === hers || l === theirs).map((l) => <Words key={l.id} line={l} />)}
    </div>
  );
}
function Words({ line: { by, text, state } }: { line: Call["said"][number] }) {
  const box = useRef<HTMLParagraphElement>(null);
  useEffect(() => { box.current!.scrollTop = box.current!.scrollHeight; }, [text]);
  return <p ref={box} data-by={by} data-cut={state === "cut_off" || undefined} dir="auto"><span className="sr">{t(by === "nora" ? "talk.byHer" : "talk.byYou")} </span>{text}{state === "cut_off" && " …"}</p>;
}
