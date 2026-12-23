// A group's music, read and changed through Nora's API.
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { acted, api, read, SignedOut, type Schemas } from "../api/client";
import type { paths } from "../api/contract.gen";
import { sampled } from "../api/demo";
import type { Act, Read } from "../api/proposed";
import { sampleSound } from "../api/sample/music";
import { samplePicture } from "../api/sample/pictures";
import { settled, submit, type Asked } from "../api/submit";
import { session } from "../shell/session";
import type { Loudness } from "./levels";

/** The list as a page reads it. `now.played_seconds` is where the song is at the moment of the answer. */
export type Music = Schemas["MusicListItem"];
/** A song in its place on the list. The same song added twice has two places. */
export type Entry = Schemas["MusicEntry"];
/** A song Nora found, or one the group has played. */
export type Song = Schemas["MusicSongItem"];
type Operation = paths["/v1/music/operations"]["post"]["requestBody"]["content"]["application/json"];
/** What can be asked. `id` is chosen by whoever asks, so the same thing asked twice is done once. */
export type Do = Operation extends infer O ? (O extends Operation ? Omit<O, "unit"> : never) : never;

/** A song that stands on the list was added, whether or not that was answered. */
const seen = (unit: string, list: Music | null) => {
  const { person } = session.get();
  if (person) for (const { song } of [...(list?.now ? [list.now.song] : []), ...(list?.next ?? [])]) settled("/v1/music/operations", person, { kind: "add", subject: song, unit });
  return list;
};
const listOf = async (unit: string): Promise<Read<Music>> => {
  const { outcome, when, payload } = await read(api.GET("/v1/music/lists", { params: { query: { unit } } }));
  return { outcome, when, payload: seen(unit, payload?.items[0] ?? null) };
};
export const loudnessOf = async (song: string): Promise<Read<Loudness>> => {
  const { outcome, when, payload } = await read(api.GET("/v1/music/songs/{id}", { params: { path: { id: song } } }));
  const loud = payload?.loudness;
  return { outcome, when, payload: loud ? { levels: Uint8Array.from(atob(loud.levels), (c) => c.charCodeAt(0)), from: loud.sounds_from, to: loud.sounds_to } : null };
};

export const music = {
  list: (unit: string) => queryOptions({ queryKey: ["music", unit], queryFn: () => listOf(unit) }),
  played: (unit: string) => infiniteQueryOptions({
    queryKey: ["music-songs", unit], initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => read(api.GET("/v1/music/songs", { params: { query: { unit, limit: 30, ...(pageParam !== null && { cursor: pageParam }) } } })),
    getNextPageParam: (last) => last.payload?.next_cursor ?? null,
  }),
  found: (unit: string, words: string) => queryOptions({
    queryKey: ["music-found", unit, words], retry: false,
    // An answer with nothing in it may be the music service's bad moment, so it is not kept.
    staleTime: ({ state: { data } }) => (data?.payload?.items.length && data.payload.complete !== false ? 300_000 : 0),
    queryFn: () => read(api.POST("/v1/music/queries", { body: { collection: "songs", unit, words, cursor: null, limit: 25 } })),
  }),
  /** It is worked out while the song is fetched, so a new one may take a moment. */
  loudness: (song: string) => queryOptions({ queryKey: ["music-loudness", song], queryFn: () => loudnessOf(song), staleTime: Infinity, refetchInterval: ({ state }) => (state.data?.payload ? false : 3_000) }),
};

/** The same without an id: one is found for it, which stays its own until Nora has answered. */
export type Ask = Do extends infer O ? (O extends { id: string } ? Omit<O, "id"> : never) : never;

/** Asks for a change in this person's name. A refusal without the list means the group's music is not theirs, or no longer. */
export async function change(unit: string, d: Do | Ask): Promise<Act & { list: Music | null }> {
  const { person } = session.get();
  if (!person) throw new SignedOut();
  const { payload, ...done } = await ("id" in d ? acted(api.POST("/v1/music/operations", { params: { header: { "Nora-Person": person } }, body: { ...d, unit } as Operation })) : submit("/v1/music/operations", person, { ...d, unit } as Asked<"/v1/music/operations">));
  return { ...done, list: seen(unit, payload?.list ?? null) };
}

/** Where a song's sound is. It is known at once, because the next song must start in the moment the last one ends. */
export const soundOf = (song: string) => (sampled ? sampleSound(song) : `/v1/music/blobs/${song}`);

/** Where a song's picture is, by the key its read gave: always Nora, so nobody else learns what was looked for. */
export const pictureOf = (key: string) => (sampled ? samplePicture(key) : `/v1/music/blobs/${key}`);
