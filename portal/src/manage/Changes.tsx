import { Fragment } from "react";
import type { Change, Place } from "../api/proposed";
import { listed, parts, t, type MessageKey } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { dayLabel, hourMinute } from "../time";
import { LOOKS_AFTER } from "./access";

/** What was changed in a unit, by whom and from where, newest first. */
export function Changes({ changes, places }: { changes: Change[]; places: Place[] }) {
  const names = useNames();
  let last: string | null = null;
  return (
    <ol className="changes">
      {changes.map((c) => {
        const day = dayLabel(Date.parse(c.at)), opens = day !== last;
        last = day;
        const place = places.find((p) => p.id === c.place), whole = place?.kind !== "room" && !!place;
        const vars = {
          who: c.by ? names([c.by]) : t("manage.host"),
          person: c.person === "anyone" ? t("manage.anyoneInside") : c.person ? names([c.person], true) : "",
          place: whole ? t("manage.allOfInside", { place: place.name ?? "" }) : c.name ?? place?.name ?? t("manage.aRoom"),
          what: listed(c.actions.filter((a) => a !== "view" || !c.actions.includes("speak")).map((a) => t(`manage.did.${a}`))),
        };
        return (
          <Fragment key={c.id}>
            {opens && <li className="onday"><h3>{day}</h3></li>}
            <li className="change">
              {c.by ? <Avatar person={c.by} /> : <span className="av none" aria-hidden="true" />}
              <div>
                <p>{t(sentence(c), vars)}</p>
                <span className="small soft">{parts([hourMinute(Date.parse(c.at)), t(`manage.via.${c.from}`)])}</span>
                {c.outcome === "incomplete" && <span className="small danger">{t("manage.unfinished")}</span>}
              </div>
            </li>
          </Fragment>
        );
      })}
    </ol>
  );
}

function sentence(c: Change): MessageKey {
  if ((c.kind === "allow" || c.kind === "retract_allow") && c.actions.every((a) => (LOOKS_AFTER as readonly string[]).includes(a))) return c.kind === "allow" ? "manage.said.keeps" : "manage.said.keepsNot";
  return `manage.said.${c.kind}`;
}
