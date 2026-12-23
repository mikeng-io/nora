import { useState, type ReactNode } from "react";
import { t } from "../i18n";
import { Avatar, hue, useNames } from "../shell/people";
import { cloth, THREADS } from "./cloth";
import { pictureOf, type Entry, type Song } from "./data";

export type Any = Entry | Song;

export const length = (seconds: number) => {
  const s = Math.floor(seconds), h = Math.floor(s / 3600), two = (n: number) => String(n).padStart(2, "0");
  return h ? `${h}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}` : `${Math.floor(s / 60)}:${two(s % 60)}`;
};

/** What is said of a song under its title, without what is not known. */
export const noted = (...said: (string | null | undefined)[]) => said.filter(Boolean).join(" · ");

/** A song's cloth: in the colour of whoever added it, in Nora's where she picked it, and in ink while it is nobody's (`free`). */
export function Cover({ song, free = false, children }: { song: Any; free?: boolean; children?: ReactNode }) {
  const { warp, second, weft } = cloth(`${song.title}\n${song.by}`);
  const by = free ? null : song.added_by;
  return (
    <span className={by ? "cloth one" : free ? "cloth" : "cloth hers"} style={by ? { "--h": hue(by.id) } as React.CSSProperties : undefined}>
      <svg viewBox={`0 0 ${THREADS} ${THREADS}`} aria-hidden="true"><path d={weft} /><path d={warp} /><path d={second} /></svg>
      {by && <Avatar person={by} />}
      {children}
    </span>
  );
}

/** The picture people know a song by, laid over its cloth once it is there; without one the cloth stays. */
export function Picture({ of }: { of: Song }) {
  const [there, setThere] = useState(false), src = pictureOf(of.picture);
  return src && <img className={there ? "pic there" : "pic"} src={src} alt="" decoding="async" onLoad={() => setThere(true)} />;
}

/** Who added a song. */
export function By({ song }: { song: Any }) {
  const names = useNames();
  return <span>{song.added_by ? names([song.added_by]) : t("music.pick")}</span>;
}
