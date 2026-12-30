import { Unserved } from "../api/client";
import { t, type MessageKey } from "../i18n";
import { list } from "../shell/people";

/** A failure worth saying where the part stands; a part that no route serves yet is named by `UnservedParts` instead. */
export const failing = (error: unknown) => (error instanceof Unserved ? null : error);

/** The parts of a page that no route serves yet, named together in one quiet line at its foot. */
export function UnservedParts({ parts }: { parts: [error: unknown, name: MessageKey][] }) {
  const away = parts.filter(([error]) => error instanceof Unserved).map(([, name]) => t(name));
  return away.length ? <p className="small soft not-yet">{t("read.notYet", { parts: list().format(away) })}</p> : null;
}

/** What stands in a picture of people that cannot be drawn. The faces go with it: on a blank box they would read as places. */
export const noMap = () => <span className="no-picture">{t("block.noMap")}</span>;
