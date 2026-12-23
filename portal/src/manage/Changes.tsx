import { useInfiniteQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";
import { readable, type Action, type Change, type Place } from "../api/managed";
import { q } from "../api/queries";
import { listed, parts, t, type MessageKey } from "../i18n";
import { useNames } from "../shell/people";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import type { Who } from "./access";
import { told } from "./Board";

/** So many are shown at first. */
const FEW = 5;
/** What was taken back at once has times a little apart, in ms. */
const APART = 2_000;
const DID: Record<`${Change["kind"]} ${Change["effect"]}`, MessageKey> = { "given allow": "manage.change.given", "taken_back allow": "manage.change.taken", "given deny": "manage.change.shut", "taken_back deny": "manage.change.back" };
const ACTIONS: Record<Action, MessageKey> = { speak: "manage.choice.talk", view: "manage.choice.look", direct: "manage.privately", manage_members: "manage.keeps.members", manage_grants: "manage.keeps.grants", delegate: "manage.keeps.delegate" };

/** Who talks sees as well, so the two together are one word. */
const what = (actions: Action[]) => listed((Object.keys(ACTIONS) as Action[]).filter((a) => actions.includes(a) && (a !== "view" || !actions.includes("speak"))).map((a) => t(ACTIONS[a])));

type Act = { change: Change; actions: Action[] };
/** What was done at once in one place is one change, however many statements it took. */
export function acts(changes: Change[]): Act[] {
  const all: Act[] = [], last = new Map<string, Act>();
  for (const change of changes) {
    const key = [change.kind, change.effect, change.resource, change.source.kind, change.changed_by?.id].join(" "), one = last.get(key);
    if (one && !one.actions.includes(change.action) && Date.parse(one.change.changed_at) - Date.parse(change.changed_at) <= APART) one.actions.push(change.action);
    else {
      const act = { change, actions: [change.action] };
      all.push(act);
      last.set(key, act);
    }
  }
  return all;
}

/** What was given to one person, or to anyone, and taken back, newest first. */
export function Changes({ who, unit, places }: { who: Who; unit: Place; places: Place[] }) {
  // Whoever may read nothing of what stands is told nothing of what changed either.
  const may = places.some(readable), read = useInfiniteQuery({ ...q.managedChanges(unit.id, who), enabled: may }), names = useNames();
  const [all, setAll] = useState(false);
  if (!may) return null;
  const pages = read.data?.pages ?? [], done = acts(pages.flatMap((p) => p.payload?.items ?? []));
  // Of the last one more may be on the next page.
  const sure = read.hasNextPage && done.length > 1 ? done.slice(0, -1) : done;
  return (
    <section>
      <h3>{t("manage.changes")}</h3>
      <ReadNotice error={read.error} what={t("manage.changes")} shownAt={read.data && read.dataUpdatedAt} />
      {!read.data && !read.error && <Waiting what={t("manage.changes")} many={3} />}
      {read.data && !done.length && <p className="small soft">{t("manage.changes.none")}</p>}
      <ol className="changes">
        {sure.slice(0, all ? undefined : FEW).map(({ change, actions }) => {
          const place = places.find((p) => p.id === change.resource), by = change.changed_by, list = change.source.kind === "member_list";
          return (
            <li key={[change.changed_at, change.kind, change.effect, change.resource, change.source.kind, actions[0]].join(" ")} data-did={change.kind === "given" && change.effect === "deny" ? "shut" : change.kind}>
              <i aria-hidden="true">{change.effect === "deny" && change.kind === "given" && <X className="i" />}</i>
              <span>{t(list && change.kind === "taken_back" ? "manage.change.ended" : DID[`${change.kind} ${change.effect}`], { what: what(actions) })}</span>
              <span className="small soft">{parts([place && told(places, place), list && t("manage.change.list"), by && t("manage.change.by", { name: names([by], true) }), clock(change.changed_at)])}</span>
            </li>
          );
        })}
      </ol>
      {pages.some((p) => p.payload?.complete === false) && <p className="small soft">{t("read.partly")}</p>}
      {(all ? read.hasNextPage : sure.length > FEW || read.hasNextPage) && (
        <button type="button" className="b q sm" disabled={read.isFetchingNextPage} onClick={() => { if (all || sure.length <= FEW) void read.fetchNextPage(); setAll(true); }}>{t("manage.changes.earlier")}</button>
      )}
    </section>
  );
}
