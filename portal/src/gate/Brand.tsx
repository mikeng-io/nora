import { siDiscord, siInstagram, siSignal, siTelegram, siWhatsapp } from "simple-icons";
import { MessageCircle } from "lucide-react";
import type { CSSProperties } from "react";

const MARKS: Record<string, { hex: string; path: string }> = { discord: siDiscord, telegram: siTelegram, signal: siSignal, whatsapp: siWhatsapp, instagram: siInstagram };

/** A platform's own mark, in its own colour. */
export function Brand({ of }: { of: string }) {
  const mark = MARKS[of];
  if (!mark) return <MessageCircle className="i" aria-hidden="true" />;
  const { hex, path } = mark;
  return <svg className="brand" viewBox="0 0 24 24" aria-hidden="true" style={{ "--brand": `#${hex}` } as CSSProperties}><path d={path} /></svg>;
}
