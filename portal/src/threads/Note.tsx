import { t } from "../i18n";
import { beyond, type Noted } from "./called";

/** What a note says beyond the name above it: what holds now, and the whole of it one step deeper. `folded`: in a list all of it waits there. */
export function Note({ note, name, folded }: { note: Noted; name: string; folded?: boolean }) {
  const says = beyond(note, name), open = folded ? [] : says.slice(0, 1), behind = folded ? says : says.slice(1);
  return (
    <>
      {open.map((said) => <p key={said} className="noted">{said}</p>)}
      {behind.length > 0 && <details className="whole"><summary>{t("thread.note")}</summary>{behind.map((said) => <p key={said} className="noted">{said}</p>)}</details>}
    </>
  );
}
