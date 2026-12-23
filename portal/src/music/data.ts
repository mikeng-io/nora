// A group's music, read and changed through Nora's API.
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { acted, api, read, SignedOut, type Schemas } from "../api/client";
import type { paths } from "../api/contract.gen";
import { sampled } from "../api/demo";
import type { Act, Read } from "../api/proposed";
import { sampleSound } from "../api/sample/music";
import { samplePicture } from "../api/sample/pictures";
import { session } from "../shell/session";
import type { Loudness } from "./levels";

/** The list as a page reads it. `now.at` is where the song is at the moment of the answer, in seconds. */
export type Music = Schemas["MusicListItem"];
/** A song in its place on the list. The same song added twice has two places. */
export type Entry = Schemas["MusicEntry"];
/** A song Nora found, or one the group has played. */
export type Song = Schemas["MusicSongItem"];
type Operation = paths["/v1/music/operations"]["post"]["requestBody"]["content"]["application/json"];
/** What can be asked. `id` is chosen by whoever asks, so the same thing asked twice is done once. */
export type Do = Operation extends infer O ? (O extends Operation ? Omit<O, "unit"> : never) : never;

const listOf = async (unit: string): Promise<Read<Music>> => {
  const { outcome, when, payload } = await read(api.GET("/v1/music/lists", { params: { query: { unit } } }));
  return { outcome, when, payload: payload?.items[0] ?? null };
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

/** Asks for a change in this person's name. A refusal without the list means the group's music is not theirs, or no longer. */
export async function change(unit: string, d: Do): Promise<Act & { list: Music | null }> {
  const { person } = session.get();
  if (!person) throw new SignedOut();
  const answer = await api.POST("/v1/music/operations", { params: { header: { "Nora-Person": person } }, body: { ...d, unit } as Operation });
  const reason = answer.data?.payload?.reason;
  return { ...(await acted(Promise.resolve(answer))), ...(reason && { reason }), list: answer.data?.payload?.list ?? null };
}

/** Where a song's sound is. It is known at once, because the next song must start in the moment the last one ends. */
export const soundOf = (song: string) => (sampled ? sampleSound(song) : `/v1/music/blobs/${song}`);

/** Where a song's picture is, by the key its read gave: always Nora, so nobody else learns what was looked for. */
export const pictureOf = (key: string) => (sampled ? samplePicture(key) : `/v1/music/blobs/${key}`);
