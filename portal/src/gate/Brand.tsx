import { siDiscord, siTelegram } from "simple-icons";
import type { CSSProperties } from "react";

const MARKS = { discord: siDiscord, telegram: siTelegram };

/** A sign-in provider's own mark, in its own colour. */
export function Brand({ of }: { of: keyof typeof MARKS }) {
  const { hex, path } = MARKS[of];
  return <svg className="brand" viewBox="0 0 24 24" aria-hidden="true" style={{ "--brand": `#${hex}` } as CSSProperties}><path d={path} /></svg>;
}
