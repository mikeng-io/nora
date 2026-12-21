import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { CalendarPlus, CornerDownRight, FileText, MessageCircle, Moon, Search, Settings, SlidersHorizontal, Sun, UserRound, UsersRound } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { q } from "../api/queries";
import { useWeek } from "../circle/data";
import { startAdding } from "../circle/moment";
import { PlaceIcon } from "../circle/parts";
import { askAbout, talk } from "../conversation/state";
import { proposed } from "../api/proposed";
import { t } from "../i18n";
import { threadsQuery, unitsOf } from "../threads/data";
import { isDark } from "./dark";
import { Spool } from "./icons";
import { Avatar, platformName, useNames } from "./people";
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
      {open && <Box />}
    </dialog>
  );
}

function Box() {
  const [text, setText] = useState("");
  const [at, setAt] = useState(0);
  const items = useItems();
  const list = useRef<HTMLUListElement>(null);
  const said = text.trim();
  const words = said.toLowerCase().split(/\s+/).filter(Boolean);
  const found = words.length ? items.filter((i) => words.every((w) => `${i.name} ${i.note ?? ""}`.toLowerCase().includes(w))).slice(0, 8) : items.slice(0, 9);
  const shown: Item[] = said ? [...found, { id: "ask", name: t("jump.ask", { text: said }), mark: icon(MessageCircle), go: () => { talk.open.set(true); void proposed.sendMessage(said, null); } }] : found;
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
          autoFocus role="combobox" aria-expanded="true" aria-controls="jump-list" aria-activedescendant={shown[chosen] ? `jump-${shown[chosen].id}` : undefined}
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
    </>
  );
}

function useItems(): Item[] {
  const navigate = useNavigate();
  const names = useNames();
  const me = useQuery(q.me).data?.payload;
  const rooms = useQuery(q.rooms).data?.payload?.items;
  const identities = useQuery(q.identities).data?.payload?.items;
  const documents = useQuery(q.documents).data?.payload?.items;
  const unit = unitsOf(rooms ?? [])[0]?.id;
  const threads = useInfiniteQuery({ ...threadsQuery(unit ?? ""), enabled: !!unit }).data?.pages.flatMap((p) => p.payload?.items ?? []);
  const week = useWeek();
  return useMemo(() => {
    const viewTransition = true;
    return [
      ...(threads ?? []).map((th) => ({ id: th.id, name: th.text ?? t("threads.untitled"), note: t("jump.thread"), mark: <Spool />, go: () => void navigate({ to: "/threads/$id", params: { id: th.id }, viewTransition }) })),
      ...(identities ?? []).map((p) => ({
        id: p.id, name: names([{ id: p.id, name: p.display_name }]), note: t("jump.person"), mark: <Avatar person={{ id: p.id, name: p.display_name }} />,
        go: week?.tracks(0).some((tr) => tr.person.id === p.id) ? () => void navigate({ to: "/circle", search: { who: p.id }, viewTransition }) : () => void navigate({ to: "/people/$id", params: { id: p.id }, viewTransition }),
      })),
      ...(week?.read.places ?? []).map((p) => ({ id: p.id, name: p.name, note: t("jump.place"), mark: <PlaceIcon place={p} />, go: () => void navigate({ to: "/circle", search: { place: p.id }, viewTransition }) })),
      ...(rooms ?? []).map((r) => ({ id: r.id, name: r.name ?? t("room.unnamed"), note: platformName(r.platform), mark: icon(UsersRound), go: () => void navigate({ to: "/rooms/$id", params: { id: r.id }, viewTransition }) })),
      ...(documents ?? []).map((d) => ({ id: d.id, name: d.title, note: t("jump.document"), mark: icon(FileText), go: () => void navigate({ to: "/documents/$id", params: { id: d.id }, viewTransition }) })),
      { id: "threads", name: t("nav.threads"), mark: <Spool />, go: () => void navigate({ to: "/", viewTransition }) },
      { id: "circle", name: t("nav.circle"), mark: icon(UsersRound), go: () => void navigate({ to: "/circle", viewTransition }) },
      { id: "documents", name: t("nav.documents"), mark: icon(FileText), go: () => void navigate({ to: "/documents", viewTransition }) },
      { id: "you", name: t("nav.you"), mark: icon(UserRound), go: () => void navigate({ to: "/you", viewTransition }) },
      ...(me?.may_manage ? [{ id: "manage", name: t("nav.manage"), mark: icon(SlidersHorizontal), go: () => void navigate({ to: "/manage", viewTransition }) }] : []),
      { id: "nora", name: "Nora", note: t("circle.noraLine"), mark: icon(CornerDownRight), go: () => void navigate({ to: "/nora", viewTransition }) },
      { id: "settings", name: t("nav.settings"), mark: icon(Settings), go: () => void navigate({ to: "/settings", viewTransition }) },
      { id: "add", name: t("jump.add"), mark: icon(CalendarPlus), go: () => void navigate({ to: "/circle", viewTransition }).then(() => startAdding("event")) },
      { id: "talk", name: t("talk.open"), mark: icon(MessageCircle), go: () => askAbout(null) },
      { id: "theme", name: t(isDark() ? "jump.light" : "jump.dark"), mark: icon(isDark() ? Sun : Moon), go: () => setTheme(isDark() ? "light" : "dark") },
    ];
  }, [threads, identities, week, rooms, documents, me, names, navigate]);
}
