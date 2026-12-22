import type { PortalLine } from "../api/messages";

/** Which of the waiting lines can go: a read shows it, or it was sent and the reads have long moved past it. */
export function shown(sent: { id: string; line?: string; sent?: number }[], lines: PortalLine[], readAt: number): string[] {
  const ids = new Set(lines.map((l) => l.id));
  return sent.filter((w) => ids.has(w.line ?? w.id) || (w.sent !== undefined && readAt > w.sent + 10_000)).map((w) => w.id);
}
