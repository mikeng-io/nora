import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useRouter } from "@tanstack/react-router";
import { ChevronLeft, Search } from "lucide-react";
import { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { Select } from "../shell/Select";
import { Nothing, Waiting } from "../shell/states";
import { unitsOf } from "../threads/data";
import { ReadNotice } from "../threads/ReadNotice";
import { UnitChoice } from "../threads/UnitChoice";
import { byMonth, monthName, monthsBack, picturesQuery, type Choosing } from "./data";
import { Look } from "./Look";
import { Tile } from "./Tile";

/** The pictures and films Nora holds that the viewer may see, with the names of those she is sure are in them (docs/design/web/gallery.md). */
export default function PicturesPage({ search }: { search: Choosing }) {
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  const unit = units.find((u) => u.id === search.unit) ?? units[0];
  return (
    <div className="in wide">
      <Link to="/circle" className="back" viewTransition><ChevronLeft className="i" aria-hidden="true" />{t("nav.circle")}</Link>
      <div className="top">
        <div>
          <h1>{t("pictures.title")}</h1>
          <p className="soft">{t("pictures.lede")}</p>
        </div>
        {units.length > 1 && <UnitChoice to="/pictures" units={units} current={unit} />}
      </div>
      <ReadNotice error={rooms.error} what={t("read.rooms")} />
      {rooms.isPending && <Waiting what={t("pictures.title")} like="wall" many={8} />}
      {rooms.data && !unit && <Nothing>{t("threads.noRooms")}</Nothing>}
      {unit && <Wall key={unit.id} unit={unit.id} search={search} />}
    </div>
  );
}

function Wall({ unit, search }: { unit: string; search: Choosing }) {
  const { person, month, open } = search;
  const [text, setText] = useState("");
  const words = useDeferredValue(text.trim());
  const pages = useInfiniteQuery({ ...picturesQuery({ unit, person, month, words: words.length > 1 ? words : "" }), placeholderData: (before) => (words.length > 1 ? before : undefined) });
  const items = useMemo(() => pages.data?.pages.flatMap((p) => p.payload?.items ?? []) ?? [], [pages.data]);
  const people = useSeen(items), names = useNames();
  const navigate = useNavigate(), router = useRouter();
  const [held, setHeld] = useState(open);
  if (open && open !== held) setHeld(open);
  const to = (next: Partial<Record<keyof Choosing, string | undefined>>, replace = true) => void navigate({ to: "/pictures", search: Object.fromEntries(Object.entries({ ...search, ...next }).filter(([, v]) => v)) as Choosing, replace, viewTransition: false });
  const at = items.findIndex((i) => i.id === open), narrowed = !!(person || month || words.length > 1);
  const months = useMemo(() => { const all = monthsBack(24); return !month || all.includes(month) ? all : [...all, month]; }, [month]);
  return (
    <>
      <div className="picking">
        <div className="search">
          <Search className="i" aria-hidden="true" />
          <input className="input" type="search" aria-label={t("pictures.search")} placeholder={t("pictures.search")} maxLength={200} value={text} onChange={(e) => setText(e.target.value)} />
        </div>
        <Select aria-label={t("pictures.when")} value={month ?? ""} onChange={(e) => to({ month: e.target.value })}>
          <option value="">{t("pictures.anyTime")}</option>
          {months.map((m) => <option key={m} value={m}>{monthName(m)}</option>)}
        </Select>
        {people.length > 0 && (
          <div className="quickopts" data-all={!person || undefined} role="group" aria-label={t("pictures.who")}>
            {people.map((p) => (
              <button key={p.id} type="button" className="chip who1" aria-pressed={p.id === person} onClick={() => to({ person: p.id === person ? undefined : p.id })}><Avatar person={p} />{names([p])}</button>
            ))}
          </div>
        )}
      </div>
      <ReadNotice error={pages.error} what={t("pictures.title")} shownAt={pages.data ? pages.dataUpdatedAt : undefined} />
      {pages.isPending && <Waiting what={t("pictures.title")} like="wall" many={8} />}
      {pages.data && !items.length && <Nothing>{t(narrowed ? "documents.noneFound" : "pictures.none")}</Nothing>}
      {byMonth(items).map(([m, some]) => (
        <section className="month" key={m}>
          <h2>{monthName(m)}</h2>
          <ul className="wall">{some.map((i) => <Tile key={i.id} item={i} search={search} held={i.id === held && !open} take={setHeld} />)}</ul>
        </section>
      ))}
      {pages.hasNextPage && <More busy={pages.isFetchingNextPage} next={() => void pages.fetchNextPage()} />}
      {open && (
        <Look
          id={open} item={items[at]} search={search} before={items[at - 1]?.id} after={at < 0 ? undefined : items[at + 1]?.id}
          go={(id) => { if (at >= items.length - 4 && pages.hasNextPage && !pages.isFetchingNextPage) void pages.fetchNextPage(); to({ open: id }); }}
          // Back leads to where it was opened from. An address that was opened by itself has nothing behind it.
          leave={() => (router.history.canGoBack() ? router.history.back() : to({ open: undefined }))}
        />
      )}
    </>
  );
}

/** Everybody named in what was shown so far, so that whoever is picked can be put back. */
function useSeen(items: Schemas["MediaItem"][]) {
  const [seen, setSeen] = useState<Schemas["MediaPerson"][]>([]);
  useEffect(() => setSeen((had) => { const more = items.flatMap((i) => i.people).filter((p, n, all) => !had.some((h) => h.id === p.id) && all.findIndex((o) => o.id === p.id) === n); return more.length ? [...had, ...more] : had; }), [items]);
  return seen;
}

/** The next of them, which come by themselves before somebody reaches the end. */
function More({ busy, next }: { busy: boolean; next: () => void }) {
  const box = useRef<HTMLButtonElement>(null), go = useRef(next);
  go.current = next;
  useEffect(() => {
    if (busy) return;
    const view = new IntersectionObserver(([e]) => { if (e?.isIntersecting) go.current(); }, { rootMargin: "900px 0px" });
    view.observe(box.current!);
    return () => view.disconnect();
  }, [busy]);
  return <button ref={box} type="button" className="b" style={{ marginTop: 24 }} disabled={busy} onClick={next}>{t("pictures.more")}</button>;
}
