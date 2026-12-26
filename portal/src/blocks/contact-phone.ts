/** A `tel:` href from a phone as authored: digits and a leading + only. The schema
 * already restricts the characters; this is the last line of defence. Null when fewer
 * than 5 digits survive, so the number is shown as plain text instead of a dead link. */
export function telHref(phone: string): string | null {
  const trimmed = phone.trim();
  const digits = trimmed.replace(/\D/g, "");
  if (digits.length < 5) return null;
  return `tel:${trimmed.startsWith("+") ? "+" : ""}${digits}`;
}
