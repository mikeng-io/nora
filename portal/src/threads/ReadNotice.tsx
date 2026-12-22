import type { ReactNode } from "react";
import { SignedOut, Unavailable } from "../api/client";
import { t } from "../i18n";
import { clock } from "../time";

/** Says why a read is missing, and how old what is still shown is. */
export function ReadNotice({ error, what, shownAt }: { error: unknown; what: string; shownAt?: number | undefined }) {
  if (!error) return null;
  if (error instanceof SignedOut) return <p className="note bad" role="status">{t("read.signedOut")}</p>;
  const lead = t(error instanceof Unavailable ? "read.cantRead" : "read.couldNotShow", { what });
  const tail = shownAt && t("read.shownAt", { time: clock(new Date(shownAt).toISOString()) });
  return <p className="note bad" role="status">{tail ? lead + t("join.sentences") + tail : lead}</p>;
}

type Reading<T> = { data?: { payload: T | null } | undefined; error: unknown; dataUpdatedAt: number };
const listed = (payload: unknown) => (Array.isArray(payload) ? payload : (payload as { items?: unknown[] } | null)?.items);

/** What a read holds, or why it cannot be shown. That there is nothing is said only once Nora has answered so. */
export function Held<T>({ read, what, none, children }: { read: Reading<T>; what: string; none?: string; children: (payload: T) => ReactNode }) {
  const payload = read.data?.payload;
  const empty = payload === null || listed(payload)?.length === 0;
  return (
    <>
      <ReadNotice error={read.error} what={what} shownAt={read.data ? read.dataUpdatedAt : undefined} />
      {empty ? none && <p className="soft">{none}</p> : payload && children(payload)}
      {(payload as { complete?: boolean } | null | undefined)?.complete === false && <p className="small soft">{t("read.partly")}</p>}
    </>
  );
}
