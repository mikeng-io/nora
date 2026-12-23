import { useQuery } from "@tanstack/react-query";
import { ArrowUpToLine, Pause, Play, Plus, SkipForward, Volume2, X } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import { live } from "../api/changes";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { unitsOf } from "../threads/data";
import { Nothing, Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { UnitChoice } from "../threads/UnitChoice";
import { Along } from "./Along";
import { Dance } from "./Dance";
import { music, type Do, type Music } from "./data";
import { Finder, NEXT, SEARCH, type AddSong } from "./Finder";
import { carry, useSettle } from "./motion";
import { By, Cover, length, noted } from "./Song";
import { here, playHere, position, stopHere, tell } from "./speaker";

const playing = (m: Music) => !!m.now && !m.now.paused && !!m.player && !m.player.quiet;

type Say = (d: Do) => Promise<boolean>;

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
        {rooms.isPending && <Waiting what={t("read.music")} like="page" many={4} />}
        {rooms.data && !unit && <Nothing>{t("threads.noRooms")}</Nothing>}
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
    const done = await tell(unit, { id: crypto.randomUUID(), kind: "add", subject: song });
    const mine = first && done.outcome === "complete" && done.list?.next.findLast((e) => e.song === song);
    return mine ? tell(unit, { id: crypto.randomUUID(), kind: "put_next", subject: mine.id }) : done;
  });
  return (
    <>
      <div className="mus-said">
        <ReadNotice error={read.error} what={t("read.music")} shownAt={read.data ? read.dataUpdatedAt : undefined} />
        {read.isPending && <Waiting what={t("read.music")} like="page" many={4} />}
        {read.data && !list && <Nothing>{t("music.nothing")}</Nothing>}
        {failure}
      </div>
      {/* Adding is what most people come for, so on a phone it is what they meet first. */}
      {list && <Finder unit={unit} add={add} busy={!!list.now} />}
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
  const at = () => (!now ? 0 : mine ? position() : Math.min(now.song.seconds, now.played_seconds + (on ? (Date.now() - told) / 1000 : 0)));
  const play = () => {
    // Called by the touch itself, or an iPhone allows no sound.
    const done = playHere(list.unit, now ? { ...list, now: { ...now, played_seconds: at() } } : list);
    void act(async () => ({ outcome: (await done) ? "complete" : "unavailable" }));
  };
  const alone = !list.player || list.player.quiet;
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
        <div className="mus-song"><h2>{t("music.nothing")}</h2><p className="soft">{t("music.nothingLine")}</p></div>
      )}
      {now && <Along at={at} of={now.song.seconds} levels={loud?.levels} />}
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
        {now && <button className="ib" onClick={() => void say({ id: crypto.randomUUID(), kind: "go_past", subject: now.song.id })} aria-label={t("music.skip")} title={t("music.skip")}><SkipForward className="i" aria-hidden="true" /></button>}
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

function Next({ music: { next, now }, say }: { music: Music; say: Say }) {
  const title = useRef<HTMLHeadingElement>(null), rows = useRef<HTMLOListElement>(null);
  useSettle(rows, next.map((s) => s.id));
  // The pressed button goes with its row, so whoever uses a keyboard goes on from the list's title.
  const change = (d: Do) => { void say(d); title.current?.focus({ preventScroll: true }); };
  return (
    <section className="blk">
      <div className="mus-head">
        <h2 ref={title} id={NEXT} tabIndex={-1}>{t("music.next")}</h2>
        {next.length > 1 && <span className="small soft">{t("music.inAll", { n: next.length, time: length(next.reduce((sum, s) => sum + s.seconds, 0)) })}</span>}
      </div>
      {next.length === 0 && <p className="soft">{t(now ? "music.nextNone" : "music.nextEmpty")}</p>}
      <ol className="strung" ref={rows}>
        {next.map((s, i) => (
          <li key={s.id} className="song">
            <Cover song={s} />
            <div><b>{s.title}</b><span className="small soft"><By song={s} /> · {noted(length(s.seconds), s.artist)}</span></div>
            {i > 0 && <button className="ib" onClick={() => change({ id: crypto.randomUUID(), kind: "put_next", subject: s.id })} aria-label={t("music.sooner", { title: s.title })} title={t("music.soonerShort")}><ArrowUpToLine className="i" aria-hidden="true" /></button>}
            <button className="ib" onClick={() => change({ id: crypto.randomUUID(), kind: "remove", subject: s.id })} aria-label={t("music.remove", { title: s.title })} title={t("music.removeShort")}><X className="i" aria-hidden="true" /></button>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** What was played, newest first, as cloths on shelves: a touch puts one on the list again. */
export function Played({ unit, revision, add }: { unit: string; revision: string; add: AddSong }) {
  const { data, error, isPending, refetch } = useQuery(music.played(unit));
  // Another song has begun, so one more was played.
  useEffect(() => void refetch(), [revision, refetch]);
  const songs = data?.payload?.items ?? [];
  if (isPending) return <Waiting what={t("music.before")} />;
  if (songs.length === 0) return <ReadNotice error={error} what={t("music.before")} />;
  return (
    <section className="blk">
      <h2>{t("music.before")}</h2>
      <ul className="shelf">
        {songs.map((s) => (
          <li key={s.id}>
            <button onClick={(e) => { carry(e.currentTarget.querySelector(".cloth")!, document.getElementById(NEXT)); void add(s.id); }} aria-label={t("music.again", { title: s.title })} aria-describedby={`played-${s.id}`}>
              <Cover song={s}><Plus className="i" aria-hidden="true" /></Cover>
              <b>{s.title}</b>
              <span id={`played-${s.id}`} className="small soft">{s.artist && <span>{s.artist}</span>}<span>{length(s.seconds)} · <By song={s} /></span></span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
