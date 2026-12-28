import { Pause, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { t } from "../i18n";
import { useOnlyHere } from "../shell/onlyHere";
import { spelt } from "./voice";

/** The one that plays: another that begins stops it. */
let playing: HTMLAudioElement | null = null;

/** A voice note or a sound, played where it stands. A browser may not know how long its own recording is; then only what has passed is told. */
export function Sound({ url, name, onLost }: { url: string; name: string; onLost?: () => void }) {
  const sound = useRef<HTMLAudioElement>(null);
  const [on, setOn] = useState(false), [at, setAt] = useState(0), [long, setLong] = useState(0);
  useOnlyHere(on);
  useEffect(() => { const mine = sound.current; return () => { if (playing === mine) playing = null; }; }, []);
  const turn = () => { const mine = sound.current!; if (mine.paused) void mine.play().catch(() => {}); else mine.pause(); };
  return (
    <div className="sound" role="group" aria-label={name}>
      <button type="button" className="ib" onClick={turn} aria-label={t(on ? "talk.pause" : "talk.play")}>{on ? <Pause className="i" aria-hidden="true" /> : <Play className="i" aria-hidden="true" />}</button>
      {long > 0 && <input type="range" min={0} max={long} step={0.1} value={Math.min(at, long)} onChange={(e) => { sound.current!.currentTime = Number(e.target.value); setAt(Number(e.target.value)); }} aria-label={t("talk.playAt")} aria-valuetext={spelt(at)} />}
      <span className="mono">{on || at ? spelt(at) : long > 0 && spelt(long)}</span>
      <audio
        ref={sound} src={url} preload="metadata" onError={onLost}
        onPlay={(e) => { if (playing !== e.currentTarget) playing?.pause(); playing = e.currentTarget; setOn(true); }} onPause={() => setOn(false)}
        onEnded={(e) => { setOn(false); setAt(0); e.currentTarget.currentTime = 0; }} onTimeUpdate={(e) => setAt(e.currentTarget.currentTime)}
        onDurationChange={(e) => setLong(Number.isFinite(e.currentTarget.duration) ? e.currentTarget.duration : 0)}
      />
    </div>
  );
}
