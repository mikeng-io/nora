import { SignedOut, Unavailable } from "../api/client";
import { clock } from "../time";

/** Says why a read is missing, and how old what is still shown is. */
export function ReadNotice({ error, what, shownAt }: { error: unknown; what: string; shownAt?: number }) {
  if (!error) return null;
  if (error instanceof SignedOut) return <p className="note bad" role="status">You are signed out.</p>;
  const tail = shownAt ? ` What you see was read at ${clock(new Date(shownAt).toISOString())}.` : "";
  const text = error instanceof Unavailable ? `${what} can't be read right now.${tail}` : `${what} could not be shown.${tail}`;
  return <p className="note bad" role="status">{text}</p>;
}
