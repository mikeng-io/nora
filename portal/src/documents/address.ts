/** What the address holds beside the document: an older version of it, and the slide it is shown at, counted from one. */
export type Reading = { version?: number; slide?: number };

/** Older addresses say `view=present` for the slides, and a version or a slide that is no number is none. */
export function readingOf(s: Record<string, unknown>): Reading {
  const whole = (v: unknown) => (/^[1-9]\d{0,8}$/.test(String(v)) ? Number(v) : undefined);
  const version = whole(s.version), slide = whole(s.slide) ?? (s.view === "present" ? 1 : undefined);
  return { ...(version && { version }), ...(slide && { slide }) };
}
