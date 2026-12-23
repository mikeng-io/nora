import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";
import { sampled } from "../api/demo";
import type { Action, Change, Place } from "../api/managed";
import { q } from "../api/queries";
import { listed, parts, t, type MessageKey } from "../i18n";
import { useNames } from "../shell/people";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import type { Who } from "./access";
import { told } from "./Board";

/** So many are shown at first. */
const FEW = 5;
const DID: Record<`${Change["kind"]} ${Change["effect"]}`, MessageKey> = { "given allow": "manage.change.given", "taken_back allow": "manage.change.taken", "given deny": "manage.change.shut", "taken_back deny": "manage.change.back" };
const ACTIONS: Record<Action, MessageKey> = { speak: "manage.choice.talk", view: "manage.choice.look", direct: "manage.privately", manage_members: "manage.keeps.members", manage_grants: "manage.keeps.grants", delegate: "manage.keeps.delegate" };

/** Who talks sees as well, so the two together are one word. */
const what = (actions: Action[]) => listed(actions.filter((a) => a !== "view" || !actions.includes("speak")).map((a) => t(ACTIONS[a])));

/** What was done at once in one place is one change, however many statements it took. */
function acts(changes: Change[]) {
  const all = new Map<string, { change: Change; actions: Action[] }>();
  for (const c of changes) {
    const key = [c.changed_at, c.kind, c.effect, c.resource, c.source.kind, c.changed_by?.id].join(" "), one = all.get(key);
    if (one) one.actions.push(c.action);
    else all.set(key, { change: c, actions: [c.action] });
  }
  return [...all].map(([key, one]) => ({ key, ...one }));
}

/** What was given to one person and taken back, newest first. No route of Nora's tells it yet. */
export function Changes({ who, unit, places }: { who: Who; unit: Place; places: Place[] }) {
  const read = useQuery({ ...q.managedChanges(unit.id, who), enabled: sampled }), names = useNames();
  const [all, setAll] = useState(false);
  if (!sampled) return null;
  return (
    <section>
      <h3>{t("manage.changes")}</h3>
      <Held read={read} what={t("manage.changes")} none={t("manage.changes.none")} many={3}>
        {(changes) => {
          const done = acts(changes);
          return (
            <>
              <ol className="changes">
                {done.slice(0, all ? undefined : FEW).map(({ key, change, actions }) => {
                  const place = places.find((p) => p.id === change.resource), by = change.changed_by;
                  return (
                    <li key={key} data-did={change.effect === "deny" ? "shut" : change.kind}>
                      <i aria-hidden="true">{change.effect === "deny" && change.kind === "given" && <X className="i" />}</i>
                      <span>{t(DID[`${change.kind} ${change.effect}`], { what: what(actions) })}</span>
                      <span className="small soft">{parts([place && told(places, place), change.source.kind === "member_list" ? t("manage.change.list") : by && t("manage.change.by", { name: names([{ id: by.id, name: by.name ?? t("manage.unnamed") }], true) }), clock(change.changed_at)])}</span>
                    </li>
                  );
                })}
              </ol>
              {done.length > FEW && !all && <button type="button" className="b q sm" onClick={() => setAll(true)}>{t("manage.changes.earlier")}</button>}
            </>
          );
        }}
      </Held>
    </section>
  );
}
