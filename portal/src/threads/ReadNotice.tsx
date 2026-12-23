import { useIsFetching, useQueryClient, type QueryFilters } from "@tanstack/react-query";
import { isValidElement, type ComponentProps, type ReactNode } from "react";
import { SignedOut, Unavailable, Unserved } from "../api/client";
import { t } from "../i18n";
import { useOffline } from "../shell/online";
import { Nothing, Waiting } from "../shell/states";
import { clock } from "../time";

/** A read on the page that failed, and may do better when it is made again. */
const failed: QueryFilters = { type: "active", predicate: ({ state: { error } }) => !!error && !(error instanceof Unserved) };

/** Asks again for everything on the page that cannot be read, for one reason mostly keeps all of it. */
function Again() {
  const client = useQueryClient(), asking = useIsFetching(failed) > 0, offline = useOffline();
  return <button type="button" className="b sm" disabled={asking || offline} onClick={() => void client.refetchQueries(failed)}>{t("lost.again")}</button>;
}

/** Says why a read is missing, and how old what is still shown is. What no route serves yet is no fault, so it is said quietly and nothing is offered. */
export function ReadNotice({ error, what, shownAt }: { error: unknown; what: string; shownAt?: number | undefined }) {
  if (!error) return null;
  if (error instanceof SignedOut) return <p className="note bad" role="status">{t("read.signedOut")}</p>;
  if (error instanceof Unserved) return <p className="unserved small soft">{t("read.unserved", { what })}</p>;
  const lead = t(error instanceof Unavailable ? "read.cantRead" : "read.couldNotShow", { what });
  const tail = shownAt && t("read.shownAt", { time: clock(new Date(shownAt).toISOString()) });
  return (
    <p className="note bad" role="status">
      <span>{tail ? lead + t("join.sentences") + tail : lead}</span>
      <Again />
    </p>
  );
}

type Reading<T> = { data?: { payload: T | null } | undefined; error: unknown; dataUpdatedAt: number };
const listed = (payload: unknown) => (Array.isArray(payload) ? payload : (payload as { items?: unknown[] } | null)?.items);

/** What a read holds, or why it cannot be shown, and until then its shape. That there is nothing is said only once Nora has answered so. */
export function Held<T>({ read, what, none, short, like, many, children }: { read: Reading<T>; what: string; /** That it was not read whole. */ short?: string; /** In a few words, or drawn where the whole page is empty. */ none?: ReactNode; children: (payload: T) => ReactNode } & Pick<ComponentProps<typeof Waiting>, "like" | "many">) {
  const payload = read.data?.payload;
  const partly = (payload as { complete?: boolean } | null | undefined)?.complete === false, empty = payload === null || listed(payload)?.length === 0;
  return (
    <>
      <ReadNotice error={read.error} what={what} shownAt={read.data ? read.dataUpdatedAt : undefined} />
      {!read.data && !read.error && <Waiting what={what} like={like} many={many} />}
      {empty ? !partly && (isValidElement(none) ? none : <Nothing>{none ?? t("read.nothing")}</Nothing>) : payload && children(payload)}
      {partly && <p className="small soft">{short ?? t("read.partly")}</p>}
    </>
  );
}
