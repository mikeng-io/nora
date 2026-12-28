import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { live } from "../api/changes";
import { demo } from "../api/demo";
import { q } from "../api/queries";
import { sampleFetch } from "../api/sample/fetch";
import { sampleMusic } from "../api/sample/music";
import { session } from "../shell/session";
import { change, music, type Music } from "./data";
import MusicPage, { Played } from "./MusicPage";
import { here, local, refused, stopHere } from "./speaker";
import { useSpeaker } from "./useSpeaker";

vi.mock("./Dance", () => ({ Dance: () => null }));
// Its links need a router, which these tests have none of.
vi.mock("../threads/UnitChoice", () => ({ UnitChoice: () => null }));
vi.mock("./data", async (real) => ({ ...(await real<typeof import("./data")>()), change: vi.fn(), soundOf: (song: string) => `/${song}`, loudnessOf: async () => ({ payload: null }) }));
// This tab played before it was loaded again.
vi.hoisted(() => {
  sessionStorage.setItem("nora/played-here", "the-page-before");
  Object.defineProperty(performance, "getEntriesByType", { configurable: true, value: () => [{ type: "reload" }] });
});

let player: Music["player"];
let empty = false;
let absent = false;
const list = vi.fn(async () => {
  if (absent) return { outcome: "nothing_found", when: new Date().toISOString(), payload: null };
  const read = sampleMusic.lists("u");
  return { ...read, payload: { ...read.payload.items[0]!, player, ...(empty && { now: null, next: [] }) } };
});
// Each test starts well after the last, so that no press of Skip is taken for the second of an earlier one.
let began = Date.now();
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  vi.setSystemTime(began += 60_000);
  list.mockClear();
  empty = false;
  absent = false;
  vi.mocked(change).mockReset();
  vi.spyOn(music, "list").mockImplementation(((unit: string) => ({ queryKey: ["music", unit], queryFn: list })) as never);
  live.set(true);
});
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); live.set(false); here.set(null); local.set(null); refused.set(null); });

/** What was played, page by page, in place of the read. */
function shelf(page: (cursor: string | null) => Promise<unknown>) {
  const real = music.played;
  vi.spyOn(music, "played").mockImplementation((unit: string) => ({ ...real(unit), queryFn: ({ pageParam }: { pageParam: string | null }) => page(pageParam) }) as never);
}

/** How often the page reads the list again in twelve seconds, once it has opened. */
async function reads() {
  const at = document.body.appendChild(document.createElement("div")), root = createRoot(at);
  const client = new QueryClient({ defaultOptions: { queries: { networkMode: "always", retry: false } } });
  client.setQueryData(q.rooms.queryKey, { payload: { items: [{ id: "r", platform: "signal", unit: "u", name: "Barbecue" }] } } as never);
  await act(async () => root.render(<QueryClientProvider client={client}><MusicPage /></QueryClientProvider>));
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
  list.mockClear();
  await act(async () => { await vi.advanceTimersByTimeAsync(12_000); });
  await act(async () => root.unmount());
  at.remove();
  return list.mock.calls.length;
}

test("with notices the list is read again only while a device plays, because nothing tells of one that falls quiet", async () => {
  player = null;
  expect(await reads()).toBe(0);
  player = { person: { id: "theo", name: "Theo" }, quiet: false, id: "p" } as unknown as Music["player"];
  expect(await reads()).toBe(1);
}, 20_000);

test("what was played says how long it is, whose it is and who added it, and a press adds it again", async () => {
  const songs = [{ id: "a", title: "Paper Boats", artist: "The Low Tide", seconds: 48, added_by: { id: "theo", name: "Theo" } }, { id: "b", title: "Kettle", artist: null, seconds: 65, added_by: null }];
  shelf(async () => ({ payload: { items: songs, next_cursor: null } }));
  const at = document.body.appendChild(document.createElement("div")), root = createRoot(at), add = vi.fn(async () => true);
  await act(async () => root.render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { networkMode: "always" } } })}><Played unit="u" revision="" add={add} /></QueryClientProvider>));
  await act(async () => { await vi.advanceTimersByTimeAsync(20); });
  const told = [...at.querySelectorAll("button")].map((b) => [b.getAttribute("aria-label"), document.getElementById(b.getAttribute("aria-describedby")!)!.textContent]);
  expect(told).toEqual([["Add Paper Boats again", "The Low Tide0:48 · Theo"], ["Add Kettle again", "1:05 · Nora's pick"]]);
  await act(async () => at.querySelectorAll("button")[1]!.click());
  expect(add.mock.calls).toEqual([["b"]]);
  await act(async () => root.unmount());
  at.remove();
});

test("the song that plays, those that come next and those that were played all show their pictures", async () => {
  player = null;
  const at = document.body.appendChild(document.createElement("div")), root = createRoot(at);
  const client = new QueryClient({ defaultOptions: { queries: { networkMode: "always", retry: false } } });
  client.setQueryData(q.rooms.queryKey, { payload: { items: [{ id: "r", platform: "signal", unit: "u", name: "Barbecue" }] } } as never);
  shelf(async () => sampleMusic.songs());
  await act(async () => root.render(<QueryClientProvider client={client}><MusicPage /></QueryClientProvider>));
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
  const shown = (where: string) => [at.querySelectorAll(`${where} .cloth`).length, at.querySelectorAll(`${where} .pic`).length];
  // Of the two that come next in the sample, and the two played, every one has a picture.
  expect([shown(".mus-song"), shown(".strung"), shown(".shelf")]).toEqual([[1, 1], [2, 2], [2, 2]]);
  await act(async () => root.unmount());
  at.remove();
});

/** The page as somebody signed in has it, once its reads have answered. */
async function open(beside?: React.ReactNode) {
  session.set({ person: "you", me: { person: { id: "you", name: "Ines" } } as never, sure: true, asking: 0 });
  const at = document.body.appendChild(document.createElement("div")), root = createRoot(at);
  const client = new QueryClient({ defaultOptions: { queries: { networkMode: "always", retry: false } } });
  client.setQueryData(q.rooms.queryKey, { payload: { items: [{ id: "r", platform: "signal", unit: "u", name: "Barbecue" }] } } as never);
  await act(async () => root.render(<QueryClientProvider client={client}>{beside}<MusicPage /></QueryClientProvider>));
  const rest = () => act(async () => { await vi.advanceTimersByTimeAsync(100); });
  await rest();
  return {
    at, rest,
    button: (label: string) => at.querySelector<HTMLButtonElement>(`[aria-label="${label}"]`)!,
    press: async (on: HTMLElement) => { await act(async () => on.click()); await rest(); },
    said: (where: string) => [...at.querySelectorAll(`${where} [role=alert]`)].map((p) => p.textContent),
    end: async () => { await act(async () => root.unmount()); at.remove(); },
  };
}
/** Answers that wait until they are given. */
function held() {
  const give: ((answer: Awaited<ReturnType<typeof change>>) => void)[] = [];
  vi.mocked(change).mockImplementation(() => new Promise((done) => give.push(done)));
  return async (answer: Partial<Awaited<ReturnType<typeof change>>>) => { await act(async () => { give.shift()!({ outcome: "complete", list: null, ...answer }); await vi.advanceTimersByTimeAsync(100); }); };
}
const kinds = () => vi.mocked(change).mock.calls.map(([, d]) => d.kind);
const somebody = (device: string) => ({ device, person: { id: "theo", name: "Theo" }, quiet: false }) as Music["player"];

test("a row being removed is dimmed and not removed twice, and what was not done is said under Next", async () => {
  player = null;
  const answer = held(), page = await open();
  const remove = () => page.at.querySelector<HTMLButtonElement>(".strung li:first-child button:last-child")!;
  await page.press(remove());
  await page.press(remove());
  expect([kinds(), page.at.querySelector(".strung li")!.className, remove().getAttribute("aria-disabled")]).toEqual([["remove"], "song going", "true"]);
  list.mockClear();
  await answer({ outcome: "unavailable" });
  expect([page.said(".mus-list .blk:first-child"), page.said(".mus-said"), page.at.querySelector(".strung li")!.className]).toEqual([["Nora did not answer. Try again."], [], "song"]);
  // How things stand is read again, for it may have been done.
  expect(list).toHaveBeenCalled();
  await page.end();
});

test("a song of the shelf is added once while unanswered, and a full list is said to be full under it", async () => {
  player = null;
  shelf(async () => sampleMusic.songs());
  const answer = held(), page = await open();
  const cloth = () => page.at.querySelector<HTMLButtonElement>(".shelf button")!;
  await page.press(cloth());
  await page.press(cloth());
  expect([kinds(), cloth().getAttribute("aria-busy")]).toEqual([["add"], "true"]);
  await answer({ outcome: "rejected", reason: "list_full" });
  expect(page.said(".mus-list .blk:last-child")).toEqual(["The list is full. Remove a song, or wait until one has played."]);
  await page.end();
});

test("what was done is said to whoever does not see the page", async () => {
  player = null;
  vi.mocked(change).mockResolvedValue({ outcome: "complete", list: null });
  const page = await open();
  const title = page.at.querySelector(".strung b")!.textContent;
  await page.press(page.button(`Remove ${title}`));
  const status = () => page.at.querySelector(".mus-said [role=status]")!.textContent;
  expect(status()).toBe(`${title} is removed`);
  player = somebody("other");
  await page.end();
});

test("on another phone the key shows at once what was asked, and is not sent twice", async () => {
  player = somebody("other");
  const answer = held(), page = await open();
  await page.press(page.button("Pause"));
  expect(page.button("Resume")).not.toBeNull();
  await page.press(page.button("Resume"));
  expect(kinds()).toEqual(["pause"]);
  await answer({ outcome: "unavailable" });
  expect([page.button("Pause") !== null, page.said(".mus-now")]).toEqual([true, ["Nora did not answer. Try again."]]);
  await page.end();
});

test("on the device that plays, the page shows what sounds there, ahead of Nora's list", async () => {
  player = somebody("this");
  vi.spyOn(music, "loudness").mockImplementation(((song: string) => ({ queryKey: ["music-loudness", song], queryFn: async () => ({ payload: null }) })) as never);
  const page = await open();
  const entry = { id: "e", song: "s", title: "Sounding Here", artist: null, seconds: 60, picture: "none", added_by: null };
  await act(async () => { here.set("u"); local.set({ entry, paused: false }); });
  await page.rest();
  const seen = () => [page.at.querySelector(".mus-song h2")!.textContent, page.at.querySelector(".mus-play")!.getAttribute("aria-label"), page.at.querySelector(".mus-where")!.textContent];
  // Its sound is not there yet, and that is said in place of where it plays.
  expect(seen()).toEqual(["Sounding Here", "Pause", "Getting the song…Stop"]);
  await act(async () => local.set({ entry, paused: true }));
  expect(seen()).toEqual(["Sounding Here", "Resume", "Playing on this deviceStop"]);
  // What was refused is said of its own group and song, and no longer once that has moved on.
  const stood = sampleMusic.lists("u").payload.items[0]!.now!;
  const no = { unit: "u", entry: stood.song.id, paused: stood.paused };
  for (const [of, lines] of [[no, ["That could not be done. Nothing changed."]], [{ ...no, unit: "other" }, []], [{ ...no, entry: "gone" }, []], [{ ...no, paused: true }, []]] as const) {
    await act(async () => refused.set(of));
    expect(page.said(".mus-now")).toEqual(lines);
  }
  await page.end();
});

test("a phone that was loaded again says the music stopped here, not that it plays elsewhere", async () => {
  player = somebody("the-page-before");
  const page = await open();
  expect(page.at.querySelector(".mus-where")!.textContent).toBe("The music stopped here when the page was loaded again.Play here");
  await page.end();
});

test("with nothing on the list, what is promised depends on whether a device plays", async () => {
  empty = true;
  for (const [who, words] of [[null, "Add a song, then press Play here on the device with the speaker."], [somebody("other"), "Add a song and it starts."]] as const) {
    player = who;
    const page = await open();
    expect(page.at.querySelector(".mus-song p")!.textContent).toBe(words);
    await page.end();
  }
});

test("older songs are shown when asked for, one page after another", async () => {
  player = null;
  const song = (id: string) => ({ id, title: id, artist: null, seconds: 60, added_by: null, picture: "none", played_at: null });
  const asked: (string | null)[] = [];
  shelf(async (cursor) => (asked.push(cursor), { payload: cursor ? { items: [song("b"), song("c")], next_cursor: null } : { items: [song("a"), song("b")], next_cursor: "more" } }));
  const page = await open();
  const titles = () => [...page.at.querySelectorAll(".shelf b")].map((b) => b.textContent);
  expect(titles()).toEqual(["a", "b"]);
  await page.press(page.at.querySelector<HTMLButtonElement>(".mus-older")!);
  expect([titles(), asked.includes("more"), page.at.querySelector(".mus-older")]).toEqual([["a", "b", "c"], true, null]);
  await page.end();
});

test("a song that was added and could not be put first is said so in what was found", async () => {
  player = null;
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.spyOn(music, "found").mockImplementation(((unit: string, words: string) => ({ queryKey: ["music-found", unit, words], queryFn: async () => sampleMusic.find(words) })) as never);
  const found = sampleMusic.find("sunday").payload.items[0]!;
  const added = { ...sampleMusic.lists("u").payload.items[0]!, player: null };
  const entry = { ...added.next[0]!, id: "new", song: found.id, title: found.title };
  vi.mocked(change).mockImplementation(async (_unit, d) => (d.kind === "add" ? { outcome: "complete", list: { ...added, next: [...added.next, entry] } } : { outcome: "unavailable", list: null }));
  const page = await open();
  const field = page.at.querySelector<HTMLInputElement>("#music-search")!;
  await act(async () => {
    field.focus();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "sunday");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  for (const _ of [1, 2, 3, 4, 5, 6]) await page.rest();
  await page.press(page.button(`Play ${found.title} next`));
  expect([kinds(), page.said(".found"), page.said(".mus-now"), page.said(".mus-list")]).toEqual([["add", "put_next"], ["Only part of this was done. Look at what stands now before you try again."], [], []]);
  vi.unstubAllGlobals();
  await page.end();
});

/** An element as far as the speaker knows one. */
class Sound extends EventTarget {
  static all: Sound[] = [];
  src = ""; paused = true; ended = false; currentTime = 0; preload = ""; readyState = 4; error: unknown = null;
  constructor() { super(); Sound.all.push(this); }
  load() { this.paused = true; }
  removeAttribute() { this.src = ""; }
  async play() { this.paused = false; }
  pause() { this.paused = true; }
}
/** This device playing, with a Nora that goes past what she is told to. `away` while she cannot be reached. */
async function playingHere() {
  vi.stubGlobal("Audio", Sound);
  vi.stubGlobal("fetch", async () => { throw new TypeError("no network"); });
  player = null;
  const nora = { away: false, passed: 0, list: sampleMusic.lists("u").payload.items[0]!, sounds: () => Sound.all.find((a) => !a.paused && !a.src.startsWith("data:"))?.src };
  let device = "";
  const stands = () => ({ ...nora.list, player: device ? { device, person: { id: "you", name: "Ines" }, quiet: false } : null });
  // Her list is what the page reads, too.
  vi.spyOn(music, "list").mockImplementation(((unit: string) => ({ queryKey: ["music", unit], queryFn: async () => ({ ...sampleMusic.lists("u"), payload: stands() }) })) as never);
  vi.mocked(change).mockImplementation(async (_unit, d) => {
    if (nora.away && d.kind === "go_past") return { outcome: "unavailable", list: null };
    if (d.kind === "play_on") device = d.subject;
    const { now, next, revision } = nora.list;
    if (d.kind === "go_past" && d.subject === now!.song.id) {
      nora.passed++;
      nora.list = { ...nora.list, revision: revision + 1, now: { song: next[0]!, played_seconds: 0, paused: false }, next: next.slice(1) };
    }
    return { outcome: "complete", list: stands() };
  });
  function Speaker() { useSpeaker(); return null; }
  const page = await open(<Speaker />);
  await page.press([...page.at.querySelectorAll<HTMLButtonElement>(".mus-keys button")].find((b) => b.textContent === "Play here")!);
  return { nora, page, title: () => page.at.querySelector(".mus-song h2")!.textContent, skipKey: () => page.button("Skip this song"), end: async () => { await act(async () => stopHere()); await page.end(); vi.unstubAllGlobals(); } };
}
/** By how far apart the two presses of a double press may come. */
test.each([0, 60, 200])("two presses of the page's Skip %i ms apart pass over one song", async (apart) => {
  const { nora, page, title, skipKey, end } = await playingHere();
  const second = nora.list.next[0]!;
  await act(async () => skipKey().click());
  // At once, before and whether or not she answers.
  expect(nora.sounds()).toBe(`/${second.song}`);
  await act(async () => { await vi.advanceTimersByTimeAsync(apart); });
  await act(async () => skipKey().click());
  await page.rest();
  expect([nora.passed, title(), nora.sounds()]).toEqual([1, second.title, `/${second.song}`]);
  await end();
}, 60_000);

test("while a skip waits for Nora another does nothing, and the page never says that nothing is left", async () => {
  const { nora, page, title, skipKey, end } = await playingHere();
  const [second, third] = nora.list.next;
  const line = () => [...page.at.querySelectorAll(".mus-now > [role=status]")].map((p) => p.textContent);
  nora.away = true;
  await page.press(skipKey());
  await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
  await page.press(skipKey());
  expect([nora.sounds(), title(), skipKey().getAttribute("aria-disabled"), line()]).toEqual([`/${second!.song}`, second!.title, "true", ["Nora has not answered yet. The list moves on when she does."]]);
  // The song ends before she has answered, and this device does not know what comes after it.
  await act(async () => { Sound.all.find((a) => !a.paused && !a.src.startsWith("data:"))!.dispatchEvent(new Event("ended")); });
  await page.rest();
  expect([title(), page.at.querySelector(".mus-song p")!.textContent, page.at.querySelector(".mus-keys button"), page.at.querySelectorAll(".strung li").length]).toEqual(["Waiting for Nora", "Nora has not answered yet. The list moves on when she does.", null, 2]);
  nora.away = false;
  await act(async () => { await vi.advanceTimersByTimeAsync(4_100); });
  await page.rest();
  expect([nora.passed, title(), nora.sounds(), line()]).toEqual([2, third!.title, `/${third!.song}`, []]);
  await end();
}, 60_000);

test("on another phone too, two presses of Skip close together are one", async () => {
  player = { device: "other", person: { id: "theo", name: "Theo" }, quiet: false } as unknown as Music["player"];
  vi.mocked(change).mockResolvedValue({ outcome: "complete", list: null });
  const page = await open();
  const press = async (after: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(after); }); await act(async () => page.button("Skip this song").click()); };
  await press(0);
  await press(200);
  expect(vi.mocked(change).mock.calls.length).toBe(1);
  await press(600);
  expect(vi.mocked(change).mock.calls.length).toBe(2);
  await page.end();
}, 60_000);

test("another group's music can be chosen on the page as it was opened, with no group in the address", async () => {
  player = null;
  const at = document.body.appendChild(document.createElement("div")), errors: unknown[] = [];
  const root = createRoot(at, { onUncaughtError: (e) => errors.push(e) });
  const client = new QueryClient({ defaultOptions: { queries: { networkMode: "always", retry: false } } });
  client.setQueryData(q.rooms.queryKey, { payload: { items: [{ id: "r", platform: "signal", unit: "u", name: "Barbecue" }, { id: "s", platform: "signal", unit: "v", name: "Choir" }] } } as never);
  const show = (unit?: string) => act(async () => root.render(<QueryClientProvider client={client}><MusicPage unit={unit} /></QueryClientProvider>));
  await show();
  await show("v");
  expect([errors, at.querySelectorAll(".mus-now").length]).toEqual([[], 1]);
  await act(async () => root.unmount());
  at.remove();
}, 60_000);

test("when a group's music is not found, neither the search box nor an add button is offered", async () => {
  absent = true;
  const page = await open();
  expect(page.at.querySelector(".nothing")?.textContent).toBe("Nothing is playing");
  expect(page.at.querySelector("#music-search")).toBeNull();
  expect([...page.at.querySelectorAll("button")].map((b) => b.textContent)).toEqual([]);
  await page.end();
});

test("the empty sample serves an empty music list rather than not found", async () => {
  demo.signedIn.set(true);
  demo.answers.set("nothing");
  try {
    const answer = await (await sampleFetch(new Request("http://localhost/v1/music/lists?unit=u"))).json();
    expect([answer.outcome, answer.payload.items]).toEqual(["ok", [{ unit: "u", revision: 0, now: null, next: [], player: null }]]);
  } finally {
    demo.answers.set("now");
  }
});
