import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useRouter } from "@tanstack/react-router";
import { ChevronLeft, Search, UserRound } from "lucide-react";
import { useDeferredValue, useEffect, useRef, useState } from "react";
import { Refused } from "../api/client";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { Select } from "../shell/Select";
import { Nothing, Waiting } from "../shell/states";
import { First, NoRooms } from "../shell/First";
import { useGroup } from "../threads/group";
import { ReadNotice } from "../threads/ReadNotice";
import { UnitChoice } from "../threads/UnitChoice";
import { byMonth, monthName, monthOf, monthsBack, pictureQuery, picturesQuery, WORDS_MOST, wordsOf, type Choosing, type Item } from "./data";
import { Look } from "./Look";
import { Tile } from "./Tile";

/** The pictures and films Nora holds that the viewer may see, with the names of those she is sure are in them (docs/design/web/gallery.md). */
export default function PicturesPage({ search }: { search: Choosing }) {
  const { units, unit, again, answered, complete, error } = useGroup(search.unit);
  return (
    <div className="in wide">
      <Link to="/circle" className="back" viewTransition><ChevronLeft className="i" aria-hidden="true" />{t("nav.circle")}</Link>
      <div className="top">
        <div>
          <h1>{t("pictures.title")}</h1>
          <p className="soft">{t("pictures.lede")}</p>
        </div>
        {!again && units.length > 1 && <UnitChoice to="/pictures" units={units} current={unit} />}
      </div>
      <ReadNotice error={error} what={t("read.rooms")} />
      {!answered && !again && !error && <Waiting what={t("pictures.title")} like="wall" many={8} />}
      {answered && !unit && <NoRooms complete={complete} />}
      {unit && <Wall key={unit.id} unit={unit.id} search={search} />}
    </div>
  );
}

function Wall({ unit, search }: { unit: string; search: Choosing }) {
  const { person, month, open } = search;
  const [text, setText] = useState(""), [settled, setSettled] = useState("");
  // What an input method is still putting together is no word yet.
  const typed = wordsOf(settled), words = useDeferredValue(typed.slice(0, WORDS_MOST).join(" ")), narrowed = !!(person || month || words);
  // Who is to be picked comes from all of them, so that whoever is no longer named is not offered either.
  const every = itemsOf(useInfiniteQuery(picturesQuery({ unit })).data);
  // While somebody types, what was found stays and pales, so that it does not come and go with every letter. For anybody else, for another month and where nothing was found it is no answer.
  const pages = useInfiniteQuery({ ...picturesQuery({ unit, person, month, words }), placeholderData: (before, of) => (before && itemsOf(before).length && String(of?.queryKey.slice(0, 4)) === String(["pictures", unit, person ?? "", month ?? ""]) ? before : undefined) }), { hasNextPage, isFetching, isError, fetchNextPage } = pages;
  const items = itemsOf(pages.data), people = seenIn([...every, ...items]), names = useNames();
  const navigate = useNavigate(), router = useRouter();
  const [held, setHeld] = useState(open);
  if (open && open !== held) setHeld(open);
  const to = (next: Partial<Record<keyof Choosing, string | undefined>>) => void navigate({ to: "/pictures", search: Object.fromEntries(Object.entries({ ...search, ...next }).filter(([, v]) => v)) as Choosing, replace: true, viewTransition: false });
  // While names cannot be read a picture comes without them, and one that somebody is in may not come at all.
  const partly = pages.data?.pages.some((p) => p.payload?.complete === false);
  // Asked for the same again she would refuse it again.
  const refused = narrowed && !pages.data && pages.error instanceof Refused;
  const at = items.findIndex((i) => i.id === open);
  const months = [...new Set([...monthsBack(24), ...every.map(monthOf), ...(month ? [month] : [])])].sort().reverse();
  // What hangs beside the opened one is read before somebody goes on to it, and one that hangs further on is read up to.
  const one = useQuery({ ...pictureQuery(open ?? ""), enabled: !!open }).data?.payload, last = items.at(-1), come = pages.data?.pages.length;
  const further = !!open && (at < 0 ? !!one && !!last && Date.parse(last.shared_at) >= Date.parse(one.shared_at) : at >= items.length - 4) && hasNextPage && !isFetching && !isError;
  useEffect(() => { if (further) void fetchNextPage(); }, [further, come, fetchNextPage]);
  return (
    <>
      <div className="picking">
        <div className="search">
          <Search className="i" aria-hidden="true" />
          <input className="input" type="search" aria-label={t("pictures.search")} placeholder={t("pictures.search")} maxLength={200} value={text} onChange={(e) => { setText(e.target.value); if (!(e.nativeEvent as InputEvent).isComposing) setSettled(e.target.value); }} onCompositionEnd={(e) => setSettled(e.currentTarget.value)} />
        </div>
        <Select aria-label={t("pictures.when")} value={month ?? ""} onChange={(e) => to({ month: e.target.value })}>
          <option value="">{t("pictures.anyTime")}</option>
          {months.map((m) => <option key={m} value={m}>{monthName(m)}</option>)}
        </Select>
        {(people.length > 0 || person) && (
          <div className="quickopts" data-all={!person || undefined} role="group" aria-label={t("pictures.who")}>
            {people.map((p) => (
              <button key={p.id} type="button" className="chip who1" aria-pressed={p.id === person} onClick={() => to({ person: p.id === person ? undefined : p.id })}><Avatar person={p} />{names([p])}</button>
            ))}
            {/* Whoever was picked can be put back, also while nobody knows their name. */}
            {person && !people.some((p) => p.id === person) && <button type="button" className="chip who1" aria-pressed="true" onClick={() => to({ person: undefined })}><UserRound className="i" aria-hidden="true" />{t("pictures.onePerson")}</button>}
          </div>
        )}
      </div>
      {typed.length > WORDS_MOST && <p className="small soft nosmall" role="status">{t("pictures.firstWords", { n: WORDS_MOST })}</p>}
      {refused && <p className="soft nosmall" role="status">{t("pictures.refused")}</p>}
      <ReadNotice error={refused ? null : pages.error} what={t("pictures.title")} shownAt={pages.data ? pages.dataUpdatedAt : undefined} />
      {/* A search looks through some at a time, so one that found nothing yet may still find something further on. */}
      {!items.length && !isError && (pages.isPending || hasNextPage) && <Waiting what={t("pictures.title")} like="wall" many={8} />}
      {partly && <p className="small soft">{t("pictures.partly")}</p>}
      {pages.data && !items.length && !hasNextPage && !partly && (narrowed ? <Nothing>{t("documents.noneFound")}</Nothing> : <First of="pictures" title="pictures.none"><p className="soft">{t("pictures.noneBrings")}</p></First>)}
      {items.length > 0 && items.every((i) => !i.small) && <p className="small soft nosmall">{t("pictures.noSmall")}</p>}
      {pages.isPlaceholderData && <p className="sr" role="status">{t("read.coming", { what: t("pictures.title") })}</p>}
      <div className="hangs" aria-busy={pages.isPlaceholderData || undefined}>
        {byMonth(items).map(([m, some]) => (
          <section className="month" key={m}>
            <h2>{monthName(m)}</h2>
            <ul className="wall">{some.map((i) => <Tile key={i.id} item={i} search={search} held={i.id === held && !open} take={setHeld} />)}</ul>
          </section>
        ))}
      </div>
      {hasNextPage && <More come={come} busy={isFetching} failed={isError} next={() => void fetchNextPage()} />}
      {open && (
        <Look
          id={open} item={items[at]} search={search} before={items[at - 1]?.id} after={at < 0 ? undefined : items[at + 1]?.id}
          go={(id) => to({ open: id })}
          afresh={() => { setText(""); setSettled(""); }}
          // Back leads to where it was opened from. An address that was opened by itself has nothing behind it.
          leave={() => (router.history.canGoBack() ? router.history.back() : to({ open: undefined }))}
        />
      )}
    </>
  );
}

const itemsOf = (data: { pages: { payload: { items: Item[] } | null }[] } | undefined) => data?.pages.flatMap((p) => p.payload?.items ?? []) ?? [];
/** Everybody named in these, each once. */
const seenIn = (items: Item[]) => [...new Map(items.flatMap((i) => i.people).map((p) => [p.id, p])).values()];

/** The next of them, which come by themselves before somebody reaches the end. After they could not be read they come only when asked for. */
function More({ come, busy, failed, next }: { /** How often some have come. */ come: number | undefined; busy: boolean; failed: boolean; next: () => void }) {
  const box = useRef<HTMLButtonElement>(null), go = useRef(next);
  go.current = next;
  useEffect(() => {
    if (busy || failed) return;
    const view = new IntersectionObserver(([e]) => { if (e?.isIntersecting) go.current(); }, { rootMargin: "900px 0px" });
    view.observe(box.current!);
    return () => view.disconnect();
  }, [come, busy, failed]);
  return <button ref={box} type="button" className="b" style={{ marginTop: 24 }} disabled={busy} onClick={next}>{t("pictures.more")}</button>;
}
