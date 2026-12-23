import { Pause, Play, Volume2 } from "lucide-react";
import { t } from "../i18n";
import { here, local, press } from "./speaker";

/** On the Music entry of the menu while this device sounds. */
export function SoundMark() {
  const unit = here.use(), own = local.use();
  return unit && own && !own.paused ? <Volume2 className="i mus-sounds" role="img" aria-label={t("music.onThis")} /> : null;
}

/** Pauses and resumes the sound of this device without going to its page. */
export function SoundKey() {
  const unit = here.use(), own = local.use();
  if (!unit || !own) return null;
  const label = t(own.paused ? "music.resume" : "music.pause");
  return (
    <button type="button" className="ib mus-key" onClick={() => press(!own.paused)} aria-label={label} title={label}>
      {own.paused ? <Play className="i" aria-hidden="true" /> : <Pause className="i" aria-hidden="true" />}
    </button>
  );
}
