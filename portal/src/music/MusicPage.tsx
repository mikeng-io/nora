import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowUpToLine, Pause, Play, Plus, SkipForward, Volume2, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { live } from "../api/changes";
import type { Done } from "../api/proposed";
import { t } from "../i18n";
import { useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { useGroup } from "../threads/group";
import { NoRooms } from "../shell/First";
import { Nothing, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { UnitChoice } from "../threads/UnitChoice";
import { Along } from "./Along";
import { Dance } from "./Dance";
import { music, type Do, type Music } from "./data";
import { Finder, NEXT, SEARCH, type AddSong } from "./Finder";
import { carry, useSettle } from "./motion";
import { usePresses } from "./presses";
import { By, Cover, length, noted } from "./Song";
import { before, here, local, passing, playHere, position, press as pressHere, refused, skip, stopHere, tell, twice } from "./speaker";

const playing = (m: Music) => !!m.now && !m.now.paused && !!m.player && !m.player.quiet;

export default function MusicPage({ unit: chosen }: { unit?: string }) {
  // The music that plays here is what they come back to. Read on every turn, chosen or not.
  const playsHere = here.use();
  const { units, unit, again, answered, complete, error } = useGroup(chosen, playsHere);
  return (
    <div className="in wide"><div className="mus">
      <div className="mus-top">
        <h1>{t("music.title")}</h1>
        {!again && units.length > 1 && <UnitChoice to="/music" units={units} current={unit} />}
        <ReadNotice error={error} what={t("read.rooms")} />
        {!answered && !again && !error && <Waiting what={t("read.music")} like="page" many={4} />}
      </div>
      {answered && !unit && <NoRooms complete={complete} />}
      {unit && <Group key={unit.id} unit={unit.id} />}
    </div></div>
  );
}

function Group({ unit }: { unit: string }) {
  // Without notices what the others do is asked for again and again. Of a device that falls quiet there is no notice.
  const told = live.use();
  const read = useQuery({ ...music.list(unit), refetchInterval: ({ state }) => (!told ? 4_000 : state.data?.payload?.player ? 10_000 : false) });
  const list = read.data?.payload;
  // After a press that failed, how things stand is read again.
  const reread = () => void read.refetch();
  const search = usePresses(reread), shelf = usePresses(reread);
  // What a press has done, for whoever does not see the page change. Counted, so that the same words are said again.
  const [[said, times], setSaid] = useState<[string, number]>(["", 0]);
  const say = (words: string) => setSaid(([, n]) => [words, n + 1]);
  const addSong = async (song: string, first?: boolean): Promise<Done> => {
    const done = await tell(unit, { kind: "add", subject: song });
    if (done.outcome !== "complete") return done;
    const entry = [done.list?.now?.song, ...(done.list?.next ?? [])].findLast((e) => e?.song === song);
    if (entry) say(t("music.addedOne", { title: entry.title }));
    if (!first || !done.list?.next.some((e) => e.id === entry?.id)) return done;
    const moved = await tell(unit, { id: crypto.randomUUID(), kind: "put_next", subject: entry!.id });
    return moved.outcome === "complete" ? moved : { outcome: "incomplete" };
  };
  const addIn = (part: typeof search): AddSong => (song, first) => part.press(`add:${song}`, () => addSong(song, first));
  return (
    <>
      <div className="mus-said">
        <ReadNotice error={read.error} what={t("read.music")} shownAt={read.data ? read.dataUpdatedAt : undefined} />
        {read.isPending && <Waiting what={t("read.music")} like="page" many={4} />}
        {read.data && !list && (
          <Nothing>
            <p>{t("music.nothing")}</p>
            <button className="b pri" style={{ marginTop: 12 }} onClick={() => document.getElementById(SEARCH)?.focus()}><Plus className="i" aria-hidden="true" />{t("music.addFirst")}</button>
          </Nothing>
        )}
        <p className="sr" role="status"><span key={times}>{said}</span></p>
      </div>
      {/* Adding is what most people come for, so on a phone it is what they meet first. */}
      {(list || read.data) && <Finder unit={unit} add={addIn(search)} busy={!!list?.now} failure={search.failure} />}
      <section className="mus-now" aria-label={t("music.now")}>
        {list && <Deck music={list} told={read.dataUpdatedAt} say={say} reread={reread} />}
      </section>
      {list && (
        <div className="mus-list">
          <Next music={list} say={say} reread={reread} />
          <Played unit={unit} revision={list.now?.song.id ?? ""} add={addIn(shelf)} adding={(song) => shelf.busy(`add:${song}`)} failure={shelf.failure} />
        </div>
      )}
    </>
  );
}

/** What plays, how far it is, and where the sound comes out. */
function Deck({ music: list, told, say, reread }: { music: Music; told: number; say: (words: string) => void; reread: () => void }) {
  const mine = here.use() === list.unit;
  const own = local.use(), no = refused.use(), passed = passing.use();
  const { press, busy, failure } = usePresses(reread);
  // What a remote has asked for and not yet been answered: the key shows it at once.
  const [asked, setAsked] = useState<boolean>();
  // On the device that plays, what sounds is what is shown, ahead of Nora's list.
  const now = mine ? own && { song: own.entry, paused: own.paused } : list.now;
  const paused = asked ?? now?.paused;
  // Silent here while Nora has not answered: her list has not moved, so it cannot be said that nothing is left.
  const waiting = mine && !own && !!passed;
  const notDone = mine && no?.unit === list.unit && no.entry === list.now?.song.id && no.paused === list.now?.paused;
  const on = mine ? !!own && !own.paused : playing(list);
  const song = now?.song.song;
  const read = useQuery({ ...music.loudness(song ?? ""), enabled: !!song }).data;
  const loud = read?.payload;
  // Nora keeps the loudness with the sound, so an answer without it says the sound is not there yet.
  const getting = on && read?.payload === null;
  // On the device that plays it is the sound itself that says where it is.
  const at = () => (mine ? position() : !list.now ? 0 : Math.min(list.now.song.seconds, list.now.played_seconds + (on ? (Date.now() - told) / 1000 : 0)));
  const play = () => {
    if (busy("here")) return;
    // Called by the touch itself, or an iPhone allows no sound.
    const done = playHere(list.unit, list.now ? { ...list, now: { ...list.now, played_seconds: at() } } : list);
    void press("here", async () => ({ outcome: (await done) ? "complete" : "unavailable" }));
  };
  const toggle = () => {
    if (mine) return pressHere(!paused);
    if (busy("toggle")) return;
    setAsked(!paused);
    void press("toggle", () => tell(list.unit, { id: crypto.randomUUID(), kind: paused ? "resume" : "pause", playing: null })).then(() => setAsked(undefined));
  };
  const goOn = (entry: string) => {
    if (mine) return void (skip() && say(t("music.skipped")));
    if (twice()) return;
    void press(`skip:${entry}`, async () => {
      const done = await tell(list.unit, { id: crypto.randomUUID(), kind: "go_past", subject: entry });
      if (done.outcome === "complete") say(t("music.skipped"));
      return done;
    });
  };
  const alone = !mine && (!list.player || list.player.quiet);
  return (
    <>
      <Dance heard={() => (on && loud ? { levels: loud.levels, at: at() } : null)} />
      {now ? (
        <div className="mus-song swap" key={now.song.id}>
          <Cover song={now.song} />
          <h2>{now.song.title}</h2>
          <p className="soft">{now.song.artist}</p>
          <p className="mus-whose"><By song={now.song} /></p>
        </div>
      ) : (
        <div className="mus-song"><h2>{t(waiting ? "music.waiting" : "music.nothing")}</h2><p className="soft">{t(waiting ? "music.listWaits" : alone ? "music.nothingLine" : "music.nothingStarts")}</p></div>
      )}
      {now && <Along at={at} of={now.song.seconds} levels={loud?.levels} />}
      <div className="mus-keys">
        {alone ? (
          <button className="b pri" onClick={play} aria-busy={busy("here")}><Volume2 className="i" aria-hidden="true" />{t("music.here")}</button>
        ) : !now ? (
          !waiting && <button className="b pri" onClick={() => document.getElementById(SEARCH)?.focus()}><Plus className="i" aria-hidden="true" />{t("music.add")}</button>
        ) : (
          <button className="mus-play" onClick={toggle} aria-label={t(paused ? "music.resume" : "music.pause")}>
            {paused ? <Play className="i" aria-hidden="true" /> : <Pause className="i" aria-hidden="true" />}
          </button>
        )}
        {now && <button className="ib" onClick={() => goOn(now.song.id)} aria-disabled={mine ? !!passed : busy(`skip:${now.song.id}`)} aria-label={t("music.skip")} title={t("music.skip")}><SkipForward className="i" aria-hidden="true" /></button>}
      </div>
      {notDone ? <p className="small danger" role="alert">{t("act.refused")}</p> : failure}
      {mine && now && passed === "unanswered" && <p className="small soft" role="status">{t("music.listWaits")}</p>}
      <Where music={list} mine={mine} getting={getting} play={play} />
    </>
  );
}

/** Which device the sound comes out of, and moving it here. */
function Where({ music: { player }, mine, getting, play }: { music: Music; mine: boolean; getting: boolean; play: () => void }) {
  const me = useMe();
  const names = useNames();
  if (mine) return <p className="mus-where small"><Volume2 className="i" aria-hidden="true" />{t(getting ? "music.getting" : "music.onThis")}<button className="b q sm" onClick={stopHere}>{t("music.stop")}</button></p>;
  if (!player) return <p className="mus-where soft small">{t("music.hereNote")}</p>;
  // To Nora the page that was loaded again is another device; to whoever holds it, it is this one.
  if (player.device === before) return <p className="mus-where small" role="status">{t("music.reloaded")}{!player.quiet && <button className="b q sm" onClick={play}>{t("music.here")}</button>}</p>;
  const own = player.person.id === me?.person.id, name = names([player.person]);
  if (player.quiet) return <p className="mus-where small danger" role="status">{own ? t("music.quietOwn") : t("music.quiet", { name })}</p>;
  return <p className="mus-where small"><Volume2 className="i" aria-hidden="true" />{getting ? t("music.getting") : own ? t("music.onOwn") : t("music.on", { name })}<button className="b q sm" onClick={play}>{t("music.move")}</button></p>;
}

function Next({ music: { unit, next, now }, say, reread }: { music: Music; say: (words: string) => void; reread: () => void }) {
  const title = useRef<HTMLHeadingElement>(null), rows = useRef<HTMLOListElement>(null);
  const { press, busy, failure } = usePresses(reread);
  useSettle(rows, next.map((s) => s.id));
  // The pressed button goes with its row, so whoever uses a keyboard goes on from the list's title.
  const change = (key: string, d: Do, done?: string) => {
    void press(key, async () => {
      const answer = await tell(unit, d);
      if (answer.outcome === "complete" && done) say(done);
      return answer;
    });
    title.current?.focus({ preventScroll: true });
  };
  return (
    <section className="blk">
      <div className="mus-head">
        <h2 ref={title} id={NEXT} tabIndex={-1}>{t("music.next")}</h2>
        {next.length > 1 && <span className="small soft">{t("music.inAll", { n: next.length, time: length(next.reduce((sum, s) => sum + s.seconds, 0)) })}</span>}
      </div>
      {failure}
      {next.length === 0 && <p className="soft">{t(now ? "music.nextNone" : "music.nextEmpty")}</p>}
      <ol className="strung" ref={rows}>
        {next.map((s, i) => {
          const going = busy(`remove:${s.id}`);
          return (
            <li key={s.id} className={going ? "song going" : "song"}>
              <Cover song={s} />
              <div><b>{s.title}</b><span className="small soft"><By song={s} /> · {noted(length(s.seconds), s.artist)}</span></div>
              {i > 0 && <button className="ib" aria-disabled={busy(`sooner:${s.id}`)} onClick={() => change(`sooner:${s.id}`, { id: crypto.randomUUID(), kind: "put_next", subject: s.id })} aria-label={t("music.sooner", { title: s.title })} title={t("music.soonerShort")}><ArrowUpToLine className="i" aria-hidden="true" /></button>}
              <button className="ib" aria-disabled={going} onClick={() => change(`remove:${s.id}`, { id: crypto.randomUUID(), kind: "remove", subject: s.id }, t("music.removedOne", { title: s.title }))} aria-label={t("music.remove", { title: s.title })} title={t("music.removeShort")}><X className="i" aria-hidden="true" /></button>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

type PlayedProps = { unit: string; revision: string; add: AddSong; adding?: (song: string) => boolean; failure?: ReactNode };

/** What was played, newest first, as cloths on shelves: a touch puts one on the list again. */
export function Played({ unit, revision, add, adding, failure }: PlayedProps) {
  const { data, error, isPending, refetch, hasNextPage, fetchNextPage, isFetchingNextPage, isFetchNextPageError } = useInfiniteQuery(music.played(unit));
  // Another song has begun, so one more was played.
  useEffect(() => void refetch(), [revision, refetch]);
  // One played again while older ones were being read stands in two pages.
  const songs = [...new Map((data?.pages ?? []).flatMap((p) => p.payload?.items ?? []).map((s) => [s.id, s])).values()];
  if (isPending) return <Waiting what={t("music.before")} />;
  if (songs.length === 0) return <ReadNotice error={error} what={t("music.before")} />;
  return (
    <section className="blk">
      <h2>{t("music.before")}</h2>
      {failure}
      <ul className="shelf">
        {songs.map((s) => (
          <li key={s.id}>
            <button aria-busy={adding?.(s.id)} onClick={(e) => { if (!adding?.(s.id)) carry(e.currentTarget.querySelector(".cloth")!, document.getElementById(NEXT)); void add(s.id); }} aria-label={t("music.again", { title: s.title })} aria-describedby={`played-${s.id}`}>
              <Cover song={s}><Plus className="i" aria-hidden="true" /></Cover>
              <b>{s.title}</b>
              <span id={`played-${s.id}`} className="small soft">{s.artist && <span>{s.artist}</span>}<span>{length(s.seconds)} · <By song={s} /></span></span>
            </button>
          </li>
        ))}
      </ul>
      {isFetchNextPageError && <ReadNotice error={error} what={t("music.before")} />}
      {hasNextPage && <button type="button" className="b sm mus-older" disabled={isFetchingNextPage} onClick={() => void fetchNextPage()}>{t("music.older")}</button>}
    </section>
  );
}
