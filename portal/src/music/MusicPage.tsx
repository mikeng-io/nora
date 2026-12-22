import { useQuery } from "@tanstack/react-query";
import { ArrowUpToLine, Check, Pause, Play, Plus, RotateCcw, Search, SkipForward, Volume2, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { live } from "../api/changes";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { Avatar, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { unitsOf } from "../threads/data";
import { ReadNotice } from "../threads/ReadNotice";
import { UnitChoice } from "../threads/UnitChoice";
import { Dance } from "./Dance";
import { music, type Do, type Entry, type Music, type Song } from "./data";
import { here, playHere, position, stopHere, tell } from "./speaker";

const length = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
const SEARCH = "music-search";
const playing = (m: Music) => !!m.now && !m.now.paused && !!m.player && !m.player.quiet;

type Say = (d: Do) => Promise<boolean>;
type AddSong = (song: string, first?: boolean) => Promise<boolean>;

export default function MusicPage({ unit: chosen }: { unit?: string }) {
  const rooms = useQuery(q.rooms);
  const units = useMemo(() => unitsOf(rooms.data?.payload?.items ?? []), [rooms.data]);
  // The music that plays here is what they come back to.
  const wanted = chosen ?? here.use();
  const unit = units.find((u) => u.id === wanted) ?? units[0];
  return (
    <div className="in wide"><div className="mus">
      <div className="mus-top">
        <h1>{t("music.title")}</h1>
        {units.length > 1 && <UnitChoice to="/music" units={units} current={unit} />}
        <ReadNotice error={rooms.error} what={t("read.rooms")} />
        {rooms.data && !unit && <p className="soft">{t("threads.noRooms")}</p>}
      </div>
      {unit && <Group key={unit.id} unit={unit.id} />}
    </div></div>
  );
}

function Group({ unit }: { unit: string }) {
  // Without notices what the others do is asked for again and again. Of a device that falls quiet there is no notice.
  const told = live.use();
  const read = useQuery({ ...music.list(unit), refetchInterval: ({ state }) => (!told ? 4_000 : state.data?.payload?.player ? 10_000 : false) });
  const list = read.data?.payload;
  const { act, failure } = useAct();
  const say: Say = (d) => act(() => tell(unit, d));
  const add: AddSong = (song, first) => act(async () => {
    const done = await tell(unit, { id: crypto.randomUUID(), kind: "add", song });
    const mine = first && done.outcome === "complete" && done.list?.next.findLast((e) => e.song === song);
    return mine ? tell(unit, { id: crypto.randomUUID(), kind: "put_next", entry: mine.id }) : done;
  });
  return (
    <>
      <div className="mus-said">
        <ReadNotice error={read.error} what={t("read.music")} shownAt={read.data ? read.dataUpdatedAt : undefined} />
        {failure}
      </div>
      {/* Adding is what most people come for, so on a phone it is what they meet first. */}
      {list && <Add unit={unit} add={add} busy={!!list.now} />}
      <section className="mus-now" aria-label={t("music.now")}>
        {list && <Deck music={list} told={read.dataUpdatedAt} say={say} act={act} />}
      </section>
      {list && (
        <div className="mus-list">
          <Next music={list} say={say} />
          <Played unit={unit} revision={list.now?.song.id ?? ""} add={add} />
        </div>
      )}
    </>
  );
}

/** What plays, how far it is, and where the sound comes out. */
function Deck({ music: list, told, say, act }: { music: Music; told: number; say: Say; act: ReturnType<typeof useAct>["act"] }) {
  const mine = here.use() === list.unit;
  const now = list.now;
  const on = playing(list);
  const song = now?.song.song;
  const loud = useQuery({ ...music.loudness(song ?? ""), enabled: !!song }).data?.payload;
  // On the device that plays it is the sound itself that says where it is.
  const at = () => (!now ? 0 : mine ? position() : Math.min(now.song.seconds, now.at + (on ? (Date.now() - told) / 1000 : 0)));
  const play = () => {
    // Called by the touch itself, or an iPhone allows no sound.
    const done = playHere(list.unit, now ? { ...list, now: { ...now, at: at() } } : list);
    void act(async () => ({ outcome: (await done) ? "complete" : "unavailable" }));
  };
  const alone = !list.player || list.player.quiet;
  return (
    <>
      <Dance heard={() => (on && loud ? { levels: loud.levels, at: at() } : null)} />
      {now ? (
        <div className="mus-song swap" key={now.song.id}>
          <h2>{now.song.title}</h2>
          <p className="soft">{now.song.by}</p>
          <By song={now.song} />
        </div>
      ) : (
        <div className="mus-song"><h2>{t("music.nothing")}</h2><p className="soft">{t("music.nothingLine")}</p></div>
      )}
      {now && <Along at={at} of={now.song.seconds} />}
      <div className="mus-keys">
        {alone ? (
          <button className="b pri" onClick={play}><Volume2 className="i" aria-hidden="true" />{t("music.here")}</button>
        ) : !now ? (
          <button className="b pri" onClick={() => document.getElementById(SEARCH)?.focus()}><Plus className="i" aria-hidden="true" />{t("music.add")}</button>
        ) : (
          <button className="mus-play" onClick={() => void say({ id: crypto.randomUUID(), kind: now.paused ? "resume" : "pause", playing: null })} aria-label={t(now.paused ? "music.resume" : "music.pause")}>
            {now.paused ? <Play className="i" aria-hidden="true" /> : <Pause className="i" aria-hidden="true" />}
          </button>
        )}
        {now && <button className="ib" onClick={() => void say({ id: crypto.randomUUID(), kind: "go_past", entry: now.song.id })} aria-label={t("music.skip")} title={t("music.skip")}><SkipForward className="i" aria-hidden="true" /></button>}
      </div>
      <Where music={list} mine={mine} play={play} />
    </>
  );
}

/** Which device the sound comes out of, and moving it here. */
function Where({ music: { player }, mine, play }: { music: Music; mine: boolean; play: () => void }) {
  const me = useMe();
  const names = useNames();
  if (!player) return <p className="mus-where soft small">{t("music.hereNote")}</p>;
  if (mine) return <p className="mus-where small"><Volume2 className="i" aria-hidden="true" />{t("music.onThis")}<button className="b q sm" onClick={stopHere}>{t("music.stop")}</button></p>;
  const own = player.person.id === me?.person.id, name = names([player.person]);
  if (player.quiet) return <p className="mus-where small danger" role="status">{own ? t("music.quietOwn") : t("music.quiet", { name })}</p>;
  return <p className="mus-where small"><Volume2 className="i" aria-hidden="true" />{own ? t("music.onOwn") : t("music.on", { name })}<button className="b q sm" onClick={play}>{t("music.move")}</button></p>;
}

function By({ song }: { song: Entry | Song }) {
  const names = useNames();
  if (!song.added_by) return <span className="mus-by small soft">{t("music.pick")}</span>;
  return <span className="mus-by small soft"><Avatar person={song.added_by} />{names([song.added_by])}</span>;
}

/** A length of thread, copper as far as the song has come. */
function Along({ at, of }: { at: () => number; of: number }) {
  const [now, setNow] = useState(at);
  const ask = useRef(at);
  ask.current = at;
  useEffect(() => {
    setNow(ask.current());
    const timer = setInterval(() => setNow(ask.current()), 500);
    return () => clearInterval(timer);
  }, [of]);
  const come = Math.min(1, now / of);
  return (
    <div className="mus-along" role="img" aria-label={t("music.position", { at: length(now), of: length(of) })}>
      <span className="mono soft">{length(now)}</span>
      <i style={{ "--played": come } as React.CSSProperties}><b /></i>
      <span className="mono soft">{length(of)}</span>
    </div>
  );
}

function Line({ song, note, children }: { song: Entry | Song; note: ReactNode; children: ReactNode }) {
  return (
    <li>
      <div className="li">
        <div><b>{song.title}</b><div className="small soft mus-note">{note}</div></div>
        {children}
      </div>
    </li>
  );
}

const noted = (song: Entry | Song) => [song.by, length(song.seconds)].filter(Boolean).join(" · ");

/** `busy` is while a song plays: only then does it matter which song comes first after it. */
function Add({ unit, add, busy }: { unit: string; add: AddSong; busy: boolean }) {
  const [text, setText] = useState("");
  const [asked, setAsked] = useState("");
  const [added, setAdded] = useState<string[]>([]);
  useEffect(() => {
    const timer = setTimeout(() => { setAsked(text.trim()); setAdded([]); }, 450);
    return () => clearTimeout(timer);
  }, [text]);
  const wanted = asked.length > 1;
  const found = useQuery({ ...music.found(unit, asked), enabled: wanted });
  return (
    <section className="mus-add">
      <div className="search">
        <Search className="i" aria-hidden="true" />
        <label className="sr" htmlFor={SEARCH}>{t("music.add")}</label>
        <input id={SEARCH} className="input" type="search" enterKeyHint="search" autoComplete="off" placeholder={t("music.search")} value={text} onChange={(e) => setText(e.target.value)} />
      </div>
      {wanted && (
        <div aria-live="polite">
          <ReadNotice error={found.error} what={t("read.songs")} />
          {found.isLoading && <p className="soft small">{t("music.looking")}</p>}
          {found.data?.payload?.items.length === 0 && <p className="soft small">{t("music.noneFound")}</p>}
          <ul className="list">
            {found.data?.payload?.items.map((f) => {
              const done = added.includes(f.id);
              // It says so at once, and takes it back when it was not done. The keys stay where they are, for whoever uses a keyboard.
              const take = async (first: boolean) => {
                if (done) return;
                setAdded((all) => [...all, f.id]);
                if (!await add(f.id, first)) setAdded((all) => all.filter((x) => x !== f.id));
              };
              return (
                <Line key={f.id} song={f} note={noted(f)}>
                  {busy && <button className="ib" aria-disabled={done} onClick={() => void take(true)} aria-label={t("music.sooner", { title: f.title })} title={t("music.soonerShort")}><ArrowUpToLine className="i" aria-hidden="true" /></button>}
                  <button className="b sm" aria-disabled={done} onClick={() => void take(false)} aria-label={t(done ? "music.addedOne" : "music.addOne", { title: f.title })}>
                    {done ? <Check className="i" aria-hidden="true" /> : <Plus className="i" aria-hidden="true" />}{t(done ? "music.added" : "music.addShort")}
                  </button>
                </Line>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
}

function Next({ music: { next, now }, say }: { music: Music; say: Say }) {
  const title = useRef<HTMLHeadingElement>(null);
  // The pressed button goes with its row, so whoever uses a keyboard goes on from the list's title.
  const change = (d: Do) => { void say(d); title.current?.focus({ preventScroll: true }); };
  return (
    <section className="blk">
      <h2 ref={title} tabIndex={-1}>{t("music.next")}</h2>
      {next.length === 0 && <p className="soft">{t(now ? "music.nextNone" : "music.nextEmpty")}</p>}
      <ol className="list">
        {next.map((s, i) => (
          <Line key={s.id} song={s} note={<><By song={s} /><span>{noted(s)}</span></>}>
            {i > 0 && <button className="ib" onClick={() => change({ id: crypto.randomUUID(), kind: "put_next", entry: s.id })} aria-label={t("music.sooner", { title: s.title })} title={t("music.soonerShort")}><ArrowUpToLine className="i" aria-hidden="true" /></button>}
            <button className="ib" onClick={() => change({ id: crypto.randomUUID(), kind: "remove", entry: s.id })} aria-label={t("music.remove", { title: s.title })} title={t("music.removeShort")}><X className="i" aria-hidden="true" /></button>
          </Line>
        ))}
      </ol>
    </section>
  );
}

function Played({ unit, revision, add }: { unit: string; revision: string; add: AddSong }) {
  const { data, refetch } = useQuery(music.played(unit));
  // Another song has begun, so one more was played.
  useEffect(() => void refetch(), [revision, refetch]);
  const songs = data?.payload?.items ?? [];
  if (songs.length === 0) return null;
  return (
    <section className="blk">
      <h2>{t("music.before")}</h2>
      <ul className="list">
        {songs.map((s) => (
          <Line key={s.id} song={s} note={<><By song={s} /><span>{noted(s)}</span></>}>
            <button className="ib" onClick={() => void add(s.id)} aria-label={t("music.again", { title: s.title })} title={t("music.againShort")}><RotateCcw className="i" aria-hidden="true" /></button>
          </Line>
        ))}
      </ul>
    </section>
  );
}
