import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowUpToLine, Check, Plus, Search, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { t, tn } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { composing } from "../shell/keys";
import { ReadNotice } from "../threads/ReadNotice";
import { music, type Song } from "./data";
import { carry } from "./motion";
import { Cover, length, noted } from "./Song";

export const SEARCH = "music-search";
export const NEXT = "music-next";
export type AddSong = (song: string, first?: boolean) => Promise<boolean>;

/** A character of Chinese, Japanese or Korean, where one is a word and may be a whole title. */
const WORD = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;

/** The words somebody typed, stronger where they stand in a title. */
function Found({ text, words }: { text: string; words: string }) {
  const parts = words.split(/\s+/).filter(Boolean).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (parts.length === 0) return text;
  return text.split(new RegExp(`(${parts.join("|")})`, "gi")).map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part));
}

/** Finds songs and lists them over the page, so what plays and what comes next stay where they are. `busy` is while a song plays: only then does it matter which comes first after it. */
export function Finder({ unit, add, busy, failure }: { unit: string; add: AddSong; busy: boolean; failure?: ReactNode }) {
  const [text, setText] = useState("");
  const [asked, setAsked] = useState("");
  const [open, setOpen] = useState(false);
  // While characters are composed, the letters that make them are not yet what is looked for.
  const [composed, setComposed] = useState(false);
  // What was asked for with Enter, which may be one letter.
  const [entered, setEntered] = useState("");
  const [added, setAdded] = useState<string[]>([]);
  const box = useRef<HTMLElement>(null), field = useRef<HTMLInputElement>(null), inRows = useRef(false);
  useEffect(() => {
    if (composed) return;
    const timer = setTimeout(() => setAsked(text.trim()), 450);
    return () => clearTimeout(timer);
  }, [text, composed]);
  useEffect(() => {
    const away = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) { inRows.current = false; setOpen(false); } };
    const slash = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || (e.target as Element).closest?.("input, textarea, [contenteditable]")) return;
      e.preventDefault();
      field.current?.focus();
    };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", slash);
    return () => { document.removeEventListener("pointerdown", away); document.removeEventListener("keydown", slash); };
  }, []);

  const enough = (words: string) => words.length > 1 || (!!words && (words === entered || WORD.test(words)));
  const wanted = enough(asked) && enough(text.trim());
  // While somebody types, the songs found stay until there is more to show. That nothing was found holds only for its own words.
  const found = useQuery({ ...music.found(unit, asked), enabled: wanted, placeholderData: keepPreviousData });
  const songs = found.data?.payload?.items;
  // Not answered yet covers more than being asked: with no way to Nora the asking waits.
  const looking = wanted && (found.isPending || found.isPlaceholderData || found.isFetching || text.trim() !== asked) && !found.error;
  const shown = open && wanted;
  // What was added is ticked for as long as the list of what was found is open.
  useEffect(() => { if (!shown) setAdded([]); }, [shown]);

  // Heard wherever the focus is, because Safari gives a pressed button none; and before the conversation, so one press closes one thing.
  useEffect(() => {
    if (!shown) return;
    const close = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // Left to itself, a search field is emptied by it, also of what was already there before the composing.
      e.preventDefault();
      if (composing(e)) return;
      field.current?.focus();
      setOpen(false);
    };
    document.addEventListener("keydown", close, true);
    return () => document.removeEventListener("keydown", close, true);
  }, [shown]);
  // The row that had the focus went with the answer it stood in.
  useLayoutEffect(() => { if (inRows.current && !box.current?.contains(document.activeElement)) field.current?.focus({ preventScroll: true }); }, [songs]);
  const keys = (e: KeyboardEvent) => {
    if (composing(e.nativeEvent)) return;
    if (e.key === "Enter" && e.target === field.current) {
      const words = text.trim();
      setAsked(words);
      setEntered(words);
      setOpen(true);
      // The same words again, after an answer with nothing in it, are asked again.
      if (words === asked && songs?.length === 0) void found.refetch();
    }
    if ((e.key !== "ArrowDown" && e.key !== "ArrowUp") || e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return;
    if (!shown) setOpen(true);
    const all = [...(box.current?.querySelectorAll<HTMLElement>(".take") ?? [])], i = all.indexOf(document.activeElement as HTMLElement);
    const to = e.key === "ArrowDown" ? all[i + 1] : i > 0 ? all[i - 1] : field.current;
    if (!to || !shown) return;
    e.preventDefault();
    to.focus();
  };

  return (
    <section className="mus-add" ref={box} onKeyDown={keys} onFocus={(e) => { inRows.current = !!(e.target as Element).closest(".found"); setOpen(true); }} onBlur={(e) => { if (e.relatedTarget && !box.current?.contains(e.relatedTarget)) { inRows.current = false; setOpen(false); } }}>
      <div className={looking ? "finder looking" : "finder"}>
        <Search className="i" aria-hidden="true" />
        <label className="sr" htmlFor={SEARCH}>{t("music.add")}</label>
        <input ref={field} id={SEARCH} type="search" enterKeyHint="search" autoComplete="off" placeholder={t("music.search")} value={text} onClick={() => setOpen(true)} onChange={(e) => { setText(e.target.value); setAdded([]); setOpen(true); }} onCompositionStart={() => setComposed(true)} onCompositionEnd={() => setComposed(false)} />
        {text ? <button className="ib" onClick={() => { setText(""); setAsked(""); field.current?.focus(); }} aria-label={t("music.clear")}><X className="i" aria-hidden="true" /></button> : <kbd>/</kbd>}
        {/* Her thread runs through the edge of the field while she looks. */}
        <svg viewBox="0 0 480 8" preserveAspectRatio="none" aria-hidden="true"><path d={`M0 4${"q10 -5 20 0t20 0".repeat(12)}`} /></svg>
      </div>
      <p className="sr" role="status">{!shown ? "" : looking ? t("music.looking") : songs ? (songs.length ? tn("music.foundSome", songs.length) : t("music.noneFound")) : ""}</p>
      {shown && (
        <Glaze className="found">
          <ReadNotice error={found.error} what={t("read.songs")} />
          {failure}
          {!songs?.length && looking && <p className="soft">{t("music.looking")}</p>}
          {songs?.length === 0 && !looking && <p className="soft">{t("music.noneFound")}</p>}
          <ul className={looking ? "stale" : undefined}>
            {songs?.map((s, i) => <Row key={s.id} song={s} at={i} words={asked} busy={busy} done={added.includes(s.id)} mark={(on) => setAdded((all) => (on ? [...all, s.id] : all.filter((x) => x !== s.id)))} add={add} />)}
          </ul>
        </Glaze>
      )}
    </section>
  );
}

function Row({ song, at, words, busy, done, mark, add }: { song: Song; at: number; words: string; busy: boolean; done: boolean; mark: (on: boolean) => void; add: AddSong }) {
  const row = useRef<HTMLLIElement>(null);
  // It says so at once, and takes it back when it was not done. The keys stay where they are, for whoever uses a keyboard.
  const take = async (first: boolean) => {
    if (done) return;
    mark(true);
    const cloth = row.current?.querySelector(".cloth");
    if (cloth) carry(cloth, document.getElementById(NEXT));
    if (!await add(song.id, first)) mark(false);
  };
  return (
    <li ref={row} className={done ? "song done" : "song"} style={{ "--i": Math.min(at, 10) } as React.CSSProperties}>
      <Cover song={song} free />
      <div><b><Found text={song.title} words={words} /></b><span className="small soft">{noted(length(song.seconds), song.artist)}</span></div>
      {busy && <button className="ib" aria-disabled={done} onClick={() => void take(true)} aria-label={t("music.sooner", { title: song.title })} title={t("music.soonerShort")}><ArrowUpToLine className="i" aria-hidden="true" /></button>}
      <button className="ib take" aria-disabled={done} onClick={() => void take(false)} aria-label={t(done ? "music.addedOne" : "music.addOne", { title: song.title })} title={t(done ? "music.added" : "music.addShort")}>
        {done ? <Check className="i" aria-hidden="true" /> : <Plus className="i" aria-hidden="true" />}
      </button>
    </li>
  );
}
