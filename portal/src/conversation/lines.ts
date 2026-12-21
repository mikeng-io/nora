import type { PortalLine, PortalLines, Read } from "../api/proposed";

/**
 * The latest lines joined to those already read, so nothing on screen goes when new ones come. When
 * so many came that the two no longer meet, the new ones stand alone and the rest is read again.
 */
export function join(old: Read<PortalLines> | undefined, fresh: Read<PortalLines>): Read<PortalLines> {
  const [had, now] = [old?.payload, fresh.payload];
  if (!had?.lines.length || !now?.lines.length) return fresh;
  const meets = had.lines.findIndex((l) => l.id === now.lines[0]!.id);
  if (meets < 0) return fresh;
  return { ...fresh, payload: { lines: [...had.lines.slice(0, meets), ...now.lines], earlier: had.earlier } };
}

/** Which of what was sent can go from the waiting lines: a read has shown it, or has long since moved past it. */
export function shown(sent: { id: string; sent?: number }[], lines: PortalLine[], readAt: number): string[] {
  const ids = new Set(lines.map((l) => l.id));
  return sent.filter((w) => w.sent && (ids.has(w.id) || readAt > w.sent + 10_000)).map((w) => w.id);
}
