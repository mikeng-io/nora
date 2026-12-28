import { useNavigate } from "@tanstack/react-router";
import { CalendarPlus, CornerDownRight, FileText, Images, MessageCircle, Moon, Music2, Search, Settings, SlidersHorizontal, Sun, UserRound, UsersRound } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { startAdding } from "../circle/moment";
import { askAbout, toTalk } from "../conversation/state";
import { add } from "../conversation/unsent";
import { useApps } from "../apps/apps";
import { t } from "../i18n";
import { useGallery } from "../pictures/data";
import { Glaze } from "./Glaze";
import { isDark } from "./dark";
import { Arches, Reaching, Spool } from "./icons";
import { useOthers } from "./others";
import { agentIcon, appIcon, openApp } from "./Places";
import { composing } from "./keys";
import { matching, useNamed, type Known } from "./records";
import { ReadNotice } from "../threads/ReadNotice";
import { useManageNamed, useMe } from "./session";
import { Nothing, Waiting } from "./states";
import { store } from "./store";
import { setTheme } from "./theme";

export const jump = store(false);

export type Item = { id: string; name: string; note?: string; mark: ReactNode; go: () => void };

/** What an area of the app brings along while it is open: it stands before all else, and is what is offered before anything is typed. */
export const beside = store<{ label: string; placeholder: string; items: Item[] } | null>(null);

const icon = (I: typeof Search) => <I className="i" aria-hidden="true" />;

/** What opens it, in a menu. */
export const Find = () => (
  <button className="find" onClick={() => jump.set(true)}>
    <Search className="i" aria-hidden="true" />
    <span className="l">{t("jump.open")}</span>
    <kbd>{/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K"}</kbd>
  </button>
);
/** One box that goes anywhere: a page, a person, a thread, a place or a document. It sends nothing: what is not found can be put into the message to Nora. */
export function Jump() {
  const open = jump.use(), label = beside.use()?.label ?? t("jump.label");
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
    <dialog ref={box} className="jump" aria-label={label} onClose={() => jump.set(false)} onClick={(e) => e.target === box.current && jump.set(false)}>
      {open && <><Glaze className="sheen" aria-hidden="true" /><Box /></>}
    </dialog>
  );
}

function Box() {
  const [text, setText] = useState("");
  /** The row that was gone to with the arrows or pointed at. Until then it is the first that was found, and never the one that writes to Nora. */
  const [at, setAt] = useState<number | null>(null);
  const { known, waits, error, partly } = useNamed(), { pages, records } = useItems(known), here = beside.use(), label = here?.label ?? t("jump.label");
  const field = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const said = text.trim();
  // Of two that match alike the page goes first, for there are few of them and nothing else leads there by its name.
  const found = said ? matching([...(here?.items ?? []), ...pages, ...records], said).slice(0, 8) : here ? here.items.slice(0, 9) : [...records.filter((r) => r.kind === "person").slice(0, 4), ...records.filter((r) => r.kind !== "person"), ...pages].slice(0, 9);
  const shown: Item[] = said ? [...found, { id: "ask", name: t("jump.ask", { text: said }), mark: icon(MessageCircle), go: () => { add(said); toTalk(); } }] : found;
  const chosen = at === null ? Math.min(0, found.length - 1) : Math.min(at, shown.length - 1);
  useEffect(() => { list.current?.children[chosen]?.scrollIntoView({ block: "nearest" }); }, [chosen]);
  const take = (i: Item) => {
    jump.set(false);
    i.go();
  };
  return (
    <>
      <label className="jumpin">
        {icon(Search)}
        <span className="sr">{label}</span>
        <input
          ref={field} autoFocus role="combobox" aria-expanded="true" aria-controls="jump-list" aria-activedescendant={shown[chosen] ? `jump-${shown[chosen].id}` : undefined}
          placeholder={here?.placeholder ?? t("jump.placeholder")} value={text}
          onChange={(e) => (setText(e.target.value), setAt(null))}
          onKeyDown={(e) => {
            if (composing(e.nativeEvent)) return;
            const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
            if (step) (e.preventDefault(), setAt((chosen + step + shown.length) % shown.length));
            else if (e.key === "Enter") { e.preventDefault(); if (shown[chosen]) take(shown[chosen]); }
          }}
        />
        <kbd>esc</kbd>
      </label>
      <ul id="jump-list" role="listbox" aria-label={label} ref={list}>
        {shown.map((i, n) => (
          <li key={i.id} id={`jump-${i.id}`} role="option" aria-selected={n === chosen} onPointerMove={() => setAt(n)} onClick={() => take(i)}>
            <span className="jm">{i.mark}</span>
            <span className="jn">{i.name}</span>
            {i.note && <span className="soft small">{i.note}</span>}
          </li>
        ))}
      </ul>
      {/* Whoever asks again goes on typing. */}
      {(waits || !!error || (said && (partly || !found.length))) && (
        <div className="jumpsays" onClick={() => field.current?.focus()}>
          {waits ? <Waiting what={t("read.names")} many={1} /> : error ? <ReadNotice error={error} what={t("read.names")} /> : partly ? <p className="small soft">{partly}</p> : <Nothing>{t("documents.noneFound")}</Nothing>}
        </div>
      )}
    </>
  );
}

function useItems(known: Known[]): { pages: Item[]; records: (Item & Pick<Known, "kind">)[] } {
  const navigate = useNavigate(), me = useMe()?.person.id;
  const manages = useManageNamed(), apps = useApps(), gallery = useGallery(), others = useOthers();
  return useMemo(() => {
    const viewTransition = true;
    // The one who looks is found as the page of their own.
    const records = known.filter((r) => r.kind !== "person" || r.id !== me).map(({ to, ...r }) => ({ ...r, go: () => void navigate({ ...to, viewTransition }) }));
    const pages = [
      { id: "threads", name: t("nav.threads"), mark: <Spool />, go: () => void navigate({ to: "/", viewTransition }) },
      { id: "circle", name: t("nav.circle"), mark: icon(UsersRound), go: () => void navigate({ to: "/circle", viewTransition }) },
      ...(gallery ? [{ id: "pictures", name: t("pictures.title"), mark: icon(Images), go: () => void navigate({ to: "/pictures", viewTransition }) }] : []),
      { id: "graph", name: t("nav.graph"), note: t("graph.title"), mark: <Arches />, go: () => void navigate({ to: "/graph", viewTransition }) },
      { id: "music", name: t("nav.music"), mark: icon(Music2), go: () => void navigate({ to: "/music", viewTransition }) },
      ...apps.map(({ name, url }, n) => ({ id: `app-${n}`, name, note: t("nav.newTab"), mark: appIcon, go: () => openApp(url) })),
      { id: "documents", name: t("nav.documents"), mark: icon(FileText), go: () => void navigate({ to: "/documents", viewTransition }) },
      { id: "you", name: t("nav.you"), mark: icon(UserRound), go: () => void navigate({ to: "/you", viewTransition }) },
      ...(manages ? [{ id: "panel", name: t("nav.panel"), mark: icon(SlidersHorizontal), go: () => void navigate({ to: "/panel", viewTransition }) }] : []),
      { id: "status", name: t("nav.status"), note: t("status.lede"), mark: <Reaching />, go: () => void navigate({ to: "/status", viewTransition }) },
      { id: "nora", name: "Nora", note: t("circle.noraLine"), mark: icon(CornerDownRight), go: () => void navigate({ to: "/nora", viewTransition }) },
      { id: "settings", name: t("nav.settings"), mark: icon(Settings), go: () => void navigate({ to: "/settings", viewTransition }) },
      ...others.map(({ id, name, url }) => ({ id: `other-${id}`, name, note: t("nav.newTab"), mark: agentIcon, go: () => openApp(url) })),
      { id: "add", name: t("jump.add"), mark: icon(CalendarPlus), go: () => void navigate({ to: "/circle", viewTransition }).then(() => startAdding("event")) },
      { id: "talk", name: t("talk.open"), mark: icon(MessageCircle), go: () => askAbout(null) },
      { id: "theme", name: t(isDark() ? "jump.light" : "jump.dark"), mark: icon(isDark() ? Sun : Moon), go: () => setTheme(isDark() ? "light" : "dark") },
    ];
    return { pages, records };
  }, [known, me, manages, apps, others, gallery, navigate]);
}
