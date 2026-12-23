import { useNavigate } from "@tanstack/react-router";
import { CalendarPlus, CornerDownRight, FileText, Images, MessageCircle, Moon, Music2, Search, Settings, SlidersHorizontal, Sun, UserRound, UsersRound } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { startAdding } from "../circle/moment";
import { askAbout, talk } from "../conversation/state";
import { say } from "../conversation/unsent";
import { t } from "../i18n";
import { Glaze } from "./Glaze";
import { isDark } from "./dark";
import { Arches, Reaching, Spool } from "./icons";
import { matching, useNamed, type Known } from "./records";
import { ReadNotice } from "../threads/ReadNotice";
import { useManages } from "./session";
import { Nothing, Waiting } from "./states";
import { store } from "./store";
import { setTheme } from "./theme";

export const jump = store(false);

type Item = { id: string; name: string; note?: string; mark: ReactNode; go: () => void };

const icon = (I: typeof Search) => <I className="i" aria-hidden="true" />;

/** One box that goes anywhere: a page, a person, a thread, a place or a document, or asks Nora. */
export function Jump() {
  const open = jump.use();
  const box = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "k" || !(e.metaKey || e.ctrlKey)) return;
      e.preventDefault();
      jump.set(!jump.get());
    };
    document.addEventListener("keydown", keys);
    return () => document.removeEventListener("keydown", keys);
  }, []);
  useEffect(() => {
    if (open) box.current?.showModal();
    else box.current?.close();
  }, [open]);
  return (
    <dialog ref={box} className="jump" aria-label={t("jump.label")} onClose={() => jump.set(false)} onClick={(e) => e.target === box.current && jump.set(false)}>
      {open && <><Glaze className="sheen" aria-hidden="true" /><Box /></>}
    </dialog>
  );
}

function Box() {
  const [text, setText] = useState("");
  const [at, setAt] = useState(0);
  const { known, waits, error } = useNamed(), items = useItems(known);
  const field = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const said = text.trim();
  const found = matching(items, said).slice(0, said ? 8 : 9);
  const shown: Item[] = said ? [...found, { id: "ask", name: t("jump.ask", { text: said }), mark: icon(MessageCircle), go: () => { talk.open.set(true); say(said, null); } }] : found;
  const chosen = Math.min(at, shown.length - 1);
  useEffect(() => { list.current?.children[chosen]?.scrollIntoView({ block: "nearest" }); }, [chosen]);
  const take = (i: Item | undefined) => {
    jump.set(false);
    i?.go();
  };
  return (
    <>
      <label className="jumpin">
        {icon(Search)}
        <span className="sr">{t("jump.label")}</span>
        <input
          ref={field} autoFocus role="combobox" aria-expanded="true" aria-controls="jump-list" aria-activedescendant={shown[chosen] ? `jump-${shown[chosen].id}` : undefined}
          placeholder={t("jump.placeholder")} value={text}
          onChange={(e) => (setText(e.target.value), setAt(0))}
          onKeyDown={(e) => {
            const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
            if (step) (e.preventDefault(), setAt((chosen + step + shown.length) % shown.length));
            else if (e.key === "Enter" && !e.nativeEvent.isComposing) (e.preventDefault(), take(shown[chosen]));
          }}
        />
        <kbd>esc</kbd>
      </label>
      <ul id="jump-list" role="listbox" aria-label={t("jump.label")} ref={list}>
        {shown.map((i, n) => (
          <li key={i.id} id={`jump-${i.id}`} role="option" aria-selected={n === chosen} onPointerMove={() => setAt(n)} onClick={() => take(i)}>
            <span className="jm">{i.mark}</span>
            <span className="jn">{i.name}</span>
            {i.note && <span className="soft small">{i.note}</span>}
          </li>
        ))}
      </ul>
      {/* Whoever asks again goes on typing. */}
      {(waits || !!error || (said && !found.length)) && (
        <div className="jumpsays" onClick={() => field.current?.focus()}>
          {waits ? <Waiting what={t("read.names")} many={1} /> : error ? <ReadNotice error={error} what={t("read.names")} /> : <Nothing>{t("documents.noneFound")}</Nothing>}
        </div>
      )}
    </>
  );
}

function useItems(records: Known[]): Item[] {
  const navigate = useNavigate();
  const manages = useManages();
  return useMemo(() => {
    const viewTransition = true;
    return [
      ...records.map(({ to, ...r }) => ({ ...r, go: () => void navigate({ ...to, viewTransition }) })),
      { id: "threads", name: t("nav.threads"), mark: <Spool />, go: () => void navigate({ to: "/", viewTransition }) },
      { id: "circle", name: t("nav.circle"), mark: icon(UsersRound), go: () => void navigate({ to: "/circle", viewTransition }) },
      { id: "pictures", name: t("pictures.title"), mark: icon(Images), go: () => void navigate({ to: "/pictures", viewTransition }) },
      { id: "graph", name: t("nav.graph"), note: t("graph.title"), mark: <Arches />, go: () => void navigate({ to: "/graph", viewTransition }) },
      { id: "music", name: t("nav.music"), mark: icon(Music2), go: () => void navigate({ to: "/music", viewTransition }) },
      { id: "documents", name: t("nav.documents"), mark: icon(FileText), go: () => void navigate({ to: "/documents", viewTransition }) },
      { id: "you", name: t("nav.you"), mark: icon(UserRound), go: () => void navigate({ to: "/you", viewTransition }) },
      ...(manages ? [{ id: "manage", name: t("nav.manage"), mark: icon(SlidersHorizontal), go: () => void navigate({ to: "/manage", viewTransition }) }] : []),
      { id: "status", name: t("nav.status"), note: t("status.lede"), mark: <Reaching />, go: () => void navigate({ to: "/status", viewTransition }) },
      { id: "nora", name: "Nora", note: t("circle.noraLine"), mark: icon(CornerDownRight), go: () => void navigate({ to: "/nora", viewTransition }) },
      { id: "settings", name: t("nav.settings"), mark: icon(Settings), go: () => void navigate({ to: "/settings", viewTransition }) },
      { id: "add", name: t("jump.add"), mark: icon(CalendarPlus), go: () => void navigate({ to: "/circle", viewTransition }).then(() => startAdding("event")) },
      { id: "talk", name: t("talk.open"), mark: icon(MessageCircle), go: () => askAbout(null) },
      { id: "theme", name: t(isDark() ? "jump.light" : "jump.dark"), mark: icon(isDark() ? Sun : Moon), go: () => setTheme(isDark() ? "light" : "dark") },
    ];
  }, [records, manages, navigate]);
}
