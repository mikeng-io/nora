import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

vi.mock("@tanstack/react-router", async (original) => ({
  CatchBoundary: (await original<typeof import("@tanstack/react-router")>()).CatchBoundary,
  Link: ({ children, to, params, search, className }: { children: ReactNode; to: string; params?: { id: string }; search?: Record<string, string>; className?: string }) => <a className={className} href={to.replace("$id", params?.id ?? "") + (search ? `?${new URLSearchParams(search)}` : "")}>{children}</a>,
  useNavigate: () => () => {},
  useRouter: () => ({ history: { location: { state: {} } } }),
}));

let root: Root, box: HTMLElement, client: QueryClient;
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  document.body.append((box = document.createElement("div")));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.resetModules();
});

/** The page's modules, afresh, over the sample or over Nora as she answers on master; `before` changes what they answer. */
async function open(page: "person" | "room", id: string, { real = false, waits = true, before }: { real?: boolean; waits?: boolean; before?: (m: Awaited<ReturnType<typeof modules>>) => void } = {}) {
  if (real) vi.stubEnv("VITE_NORA_DATA", "api");
  const m = await modules();
  if (real) vi.stubGlobal("fetch", (asked: Request) => m.sampleFetch(asked));
  before?.(m);
  m.session.set({ ...m.session.get(), sure: true, person: "person-you", me: { person: { id: "person-you", name: "Ines" }, operator: false } });
  client = m.newCache();
  root = createRoot(box);
  /** The frame's read of where people are, without which nobody is anywhere. */
  const Beside = () => (m.useSignalRead(), null);
  await act(async () => root.render(<QueryClientProvider client={client}><Beside />{page === "person" ? <m.PersonPage id={id} /> : <m.RoomPage id={id} />}</QueryClientProvider>));
  if (!waits) return m;
  await sees(() => expect([client.isFetching(), !!box.querySelector("h1, .nothing")]).toEqual([0, true]));
  // What one read found may set another off, and an answer is told a moment after it came.
  await act(async () => { await new Promise((told) => setTimeout(told)); });
  await sees(() => expect(client.isFetching()).toBe(0));
  return m;
}
async function modules() {
  return {
    PersonPage: (await import("./PersonPage")).PersonPage,
    RoomPage: (await import("../rooms/RoomPage")).RoomPage,
    newCache: (await import("../api/cache")).newCache,
    session: (await import("../shell/session")).session,
    proposed: (await import("../api/proposed")).proposed,
    demo: (await import("../api/demo")).demo,
    sampleFetch: (await import("../api/sample/fetch")).sampleFetch,
    useSignalRead: (await import("../circle/signal")).useSignalRead,
    client: await import("../api/client"),
    routes: (await import("../api/sample/fetch")).routes,
  };
}
/** Answers one of the sample's reads in a way of its own, until the modules are loaded anew. */
const answers = (path: RegExp, outcome: "ok" | "nothing_found" | "unavailable", items: object[] = [], complete = true) => ({ routes }: Awaited<ReturnType<typeof modules>>) =>
  void routes.unshift(["GET", path, () => new Response(JSON.stringify({ outcome, when: new Date().toISOString(), payload: outcome === "ok" ? { items, complete, next_cursor: null, order: "" } : null }), { status: outcome === "unavailable" ? 503 : 200 })]);
const MEMBERS = /\/rooms\/[^/]+\/members$/;
const sees = (is: () => void) => act(async () => { await vi.waitFor(is, { timeout: 4_000 }); });
const all = (what: string, within: ParentNode = box) => [...within.querySelectorAll(what)].map((e) => e.textContent!);
const section = (name: string) => [...box.querySelectorAll(".blk")].find((b) => b.querySelector("h2")?.textContent === name);
const rows = (name: string) => [...(section(name)?.querySelectorAll(".li > div > b") ?? [])].map((b) => b.textContent);
const now = async () => new Date().toISOString();

test("on another's page a row says what they answered, leaves out what they will miss, and asks the viewer nothing", async () => {
  await open("person", "person-mei");
  await sees(() => expect(rows("Coming up")).toEqual(["Print night at Mei's studio on Monday", "Find a place for Wednesday's dinner"]));
  expect(all(".li .small:not(.soft) ~ .small:not(.soft)", section("Coming up")!)).toEqual(["Made by Mei"]);
  await act(async () => root.unmount());
  // Theo made the football, which the viewer has yet to answer.
  await open("person", "person-theo");
  await sees(() => expect(rows("Coming up")).toContain("Football at the park pitches tonight"));
  expect(section("Coming up")!.querySelector("[role=group]")).toBeNull();
});

test("where somebody is comes with its age, on their page and in the list of a room", async () => {
  for (const [page, id, row] of [["person", "person-theo", ".top p"], ["room", "room-hikers", ".side a[href$=person-theo] .small"]] as const) {
    await open(page, id);
    type Positions = { payload: { items: { person: { id: string }; position: { taken_at: string; driving: boolean } | null }[] } };
    await act(async () => void client.setQueryData(["positions"], (was: Positions | undefined) => {
      const read = structuredClone(was!);
      const theirs = read.payload.items.find((p) => p.person.id === "person-theo")!.position!;
      Object.assign(theirs, { driving: true, taken_at: new Date(Date.parse(theirs.taken_at) - 40 * 60_000).toISOString() });
      return read;
    }));
    await sees(() => expect([page, all(row)]).toEqual([page, [expect.stringMatching(/^Driving.* · 4[01] min ago$/)]]));
    await act(async () => root.unmount());
  }
  root = createRoot(box);
});

test("on one's own page the answer is still asked for, the page has one's name and offers to ask nothing about them", async () => {
  await open("person", "person-you");
  await sees(() => expect(box.querySelector("[role=group]")).not.toBeNull());
  expect([all("h1"), all(".top button")]).toEqual([["Ines"], []]);
});

test("one's own page is headed You where Nora cannot tell one's name", async () => {
  const nameless = { id: "person-you", name: null, self: true, look: null };
  await open("person", "person-you", { before: ({ routes }) => void routes.unshift(["GET", /\/identities\/person-you$/, () => new Response(JSON.stringify({ outcome: "ok", when: new Date().toISOString(), payload: nameless }))]) });
  await sees(() => expect(all("h1")).toEqual(["You"]));
});

test("a person is read by themselves, so one missing from a list that came short is not called not there", async () => {
  await open("person", "person-theo", { before: answers(/\/identities$/, "ok", [{ id: "person-you", name: "Ines", self: true, look: null }], false) });
  expect([all("h1"), all(".nothing")]).toEqual([["Theo"], []]);
});

test("a person Nora does not have for the viewer is not there, and one she cannot read is not called that", async () => {
  await open("person", "person-nobody");
  expect(all(".nothing")).toEqual(["This person is not there for you."]);
  await act(async () => root.unmount());
  await open("person", "person-theo", { waits: false, before: answers(/\/identities\/person-theo$/, "unavailable") });
  await sees(() => expect(box.querySelector(".note.bad")).not.toBeNull());
  expect(all(".nothing")).toEqual([]);
});

type Asked = Record<string, (payload: { items: any[] }) => object>;
/** Nora's answers on master, some of them changed. */
const instead = (change: Asked) => (m: Awaited<ReturnType<typeof modules>>) => vi.stubGlobal("fetch", async (asked: Request) => {
  const answer = await m.sampleFetch(asked), to = change[new URL(asked.url).pathname];
  if (!to) return answer;
  const body = await answer.json();
  return new Response(JSON.stringify({ ...body, payload: { ...body.payload, ...to(body.payload) } }));
});
const POSITIONS = "/v1/presence/positions", STAYS = "/v1/presence/stays";
/** What stands on the page of somebody: under their name, the headings, whether there is a map, and the quiet line. */
const page = () => [all("h1"), all(".top p"), all(".blk h2"), !!box.querySelector(".scene"), all(".not-yet")];

test("the page of somebody says where they are and how their day went, as the map does", async () => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date(2026, 11, 24, 14, 20) });
  const since = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString();
  const stay = (name: string, from: number, to: number) => ({ id: name, person: { id: "person-theo", name: "Theo" }, place: { id: name, name }, point: { longitude: 0, latitude: 0, accuracy_m: 20 }, since: since(from), until: since(to) });
  const near = (p: { items: any[] }) => ({ items: p.items.map((i) => (i.person.id === "person-theo" ? { ...i, since: since(2), place: { id: "home", name: "Home" } } : i)) });
  await open("person", "person-theo", { real: true, before: instead({ [POSITIONS]: near, [STAYS]: () => ({ items: [stay("Home", 2, 0), stay("Office", 5, 2)] }) }) });
  await sees(() => expect(page()).toEqual([["Theo"], [expect.stringMatching(/^At Home · 2 h · Seen just now$/)], ["Coming up", "Threads", "Pictures", "Today", "Time", "Places", "Rooms you share"], true, []]));
  expect([all(".top button"), all(".note")]).toEqual([["Ask Nora about them"], []]);
  await act(async () => root.unmount());
  vi.resetModules();
  // Where they are now was said under the name already.
  await open("person", "person-theo", { real: true, before: instead({ [POSITIONS]: near, [STAYS]: () => ({ items: [stay("Home", 2, 0)] }), "/v1/presence/trips": () => ({ items: [] }) }) });
  await sees(() => expect(page()).toEqual([["Theo"], [expect.stringMatching(/^At Home · 2 h · Seen just now$/)], ["Coming up", "Threads", "Pictures", "Time", "Places", "Rooms you share"], true, []]));
});

test("somebody's page says no more of where they are than the map: that they do not share, or nothing where it leaves them out", async () => {
  await open("person", "person-ravi", { real: true });
  await sees(() => expect(page()).toEqual([["Ravi"], ["Not sharing where they are"], ["Coming up", "Threads", "Pictures", "Places", "Rooms you share"], false, []]));
  await act(async () => root.unmount());
  vi.resetModules();
  await open("person", "person-ravi", { real: true, before: instead({ [POSITIONS]: (p) => ({ items: p.items.filter((i) => i.person.id !== "person-ravi") }) }) });
  await sees(() => expect(page()).toEqual([["Ravi"], [], ["Coming up", "Threads", "Pictures", "Places", "Rooms you share"], false, []]));
});

/** The threads' own answer, changed or held back before the page has it. */
const threadsAnswer = (change: (payload: object) => object) => (m: Awaited<ReturnType<typeof modules>>) => {
  const get = m.client.api.GET.bind(m.client.api) as (...a: unknown[]) => Promise<{ data: { payload: object }; response: Response }>;
  vi.spyOn(m.client.api, "GET").mockImplementation((async (path: string, ...rest: unknown[]) => {
    const answer = await get(path, ...rest);
    if (path !== "/v1/graph/threads") return answer;
    return { ...answer, data: { ...answer.data, payload: change(answer.data.payload) } };
  }) as never);
};

test("threads that were not all read are not called none", async () => {
  await open("person", "person-you", { before: threadsAnswer((payload) => ({ ...payload, items: [], complete: false })) });
  expect(all("p", section("Threads")!)).toEqual(["There is more than could be shown here."]);
});

test("a large room shows its first eight people, and the rest on request with the keyboard on the first of them", async () => {
  const forty = Array.from({ length: 40 }, (_, i) => ({ id: `p${i}`, name: `Member ${i + 1}` }));
  await open("room", "room-hikers", { before: answers(MEMBERS, "ok", forty) });
  await sees(() => expect(rows("People")).toHaveLength(8));
  const more = section("People")!.querySelector<HTMLButtonElement>(".show-all")!;
  expect(more.textContent).toBe("Show all 40");
  await act(async () => more.click());
  expect([rows("People").length, section("People")!.querySelector(".show-all"), document.activeElement?.querySelector("b")?.textContent]).toEqual([40, null, "Member 9"]);
});

test("a map picture that cannot be drawn says so", async () => {
  const m = await open("person", "person-theo");
  await sees(() => expect(box.querySelector(".scene .picture")).not.toBeNull());
  await act(async () => m.demo.offline.set(true));
  expect(all(".scene .no-picture")).toEqual(["The map can't be drawn right now."]);
  await act(async () => m.demo.offline.set(false));
});

/** The newest files of the hikers, from Nora and from each other. */
const FILES = ["ridge-walk-kit-list.pdf", "peak-trail.pdf", "birdsong-at-the-reservoir.wav", "the-view-from-the-ridge.png", "دليل المسار إلى القمة.pdf"];

test("in a room of today what is served is shown, and nothing is said to be missing", async () => {
  await open("room", "room-hikers", { real: true });
  await sees(() => expect([rows("Documents"), rows("Files")]).toEqual([["The Peak on Sunday"], FILES]));
  expect([all(".not-yet"), all(".note"), all(".blk h2"), all(".who-here")]).toEqual([[], [], ["Threads", "Coming up", "Documents", "Files", "People"], [""]]);
  expect(rows("People")).toEqual(["You", "Mei", "Ravi", "Theo"]);
});

test("a person of today is read from Nora: their name, the rooms shared with them and the places that are theirs", async () => {
  for (const [id, heads, named] of [["person-theo", "Rooms you share", ["#general", "Flat 12", "Sunday hikers"]], ["person-mei", "Rooms you share", ["#general", "Sunday hikers"]], ["person-you", "Rooms", ["#general", "Flat 12", "Sunday hikers"]]] as const) {
    await open("person", id, { real: true });
    await sees(() => expect(rows(heads).sort()).toEqual(named));
    expect([rows("Places"), all(".note, .top button")]).toEqual([{ "person-theo": ["Flat 12"], "person-mei": [], "person-you": ["Flat 12", "Tide Coffee"] }[id], id === "person-you" ? [] : ["Ask Nora about them"]]);
    await act(async () => root.unmount());
    vi.resetModules();
  }
  root = createRoot(box);
});

test("a room whose people were not all read says that not everybody can be shown, and one that is open to anyone that they are not told", async () => {
  await open("room", "room-hikers", { before: answers(MEMBERS, "ok", [{ id: "person-you", name: "Ines" }], false) });
  await sees(() => expect(section("People")!.textContent).toContain("Not everybody can be shown now."));
  // Read out as who is here, they would seem to be alone.
  expect([rows("People"), box.querySelector(".who-here")]).toEqual([["You"], null]);
  await act(async () => root.unmount());
  vi.resetModules();
  await open("room", "room-hikers", { before: answers(MEMBERS, "ok", [], false) });
  await sees(() => expect(section("People")!.textContent).toBe("PeopleNot everybody can be shown now."));
  await act(async () => root.unmount());
  vi.resetModules();
  await open("room", "room-hikers", { before: answers(MEMBERS, "nothing_found") });
  await sees(() => expect(section("People")!.textContent).toBe("PeopleOnly people in this room see who is in it."));
});

test("a room's documents and files are its own by its id, whatever it is called", async () => {
  type Rooms = { payload: { items: { id: string; name: string | null }[] } };
  for (const rename of [(n: string) => (n === "room-hikers" ? null : "Flat 12"), () => "Sunday hikers"]) {
    await open("room", "room-hikers", { before: (m) => {
      const get = m.client.api.GET.bind(m.client.api) as (...a: unknown[]) => Promise<{ data: unknown; response: Response }>;
      vi.spyOn(m.client.api, "GET").mockImplementation((async (path: string, ...rest: unknown[]) => {
        const answer = await get(path, ...rest);
        const renamed = (r: { id: string }) => ({ ...r, name: rename(r.id) });
        // One document and one file more wherever Nora is not asked for this room alone.
        const { room } = (rest[0] as { params?: { query?: { room?: string } } } | undefined)?.params?.query ?? {};
        if ((path === "/v1/files/documents" || path === "/v1/files/exports") && room !== "room-hikers") {
          const held = answer.data as { payload: { items: { id: string; title: string; room: object | null }[] } };
          return { ...answer, data: { ...held, payload: { ...held.payload, items: [...held.payload.items, { ...held.payload.items[0]!, id: "roomless", title: "Of no room", room: null }] } } };
        }
        if (path === "/v1/management/rooms") return { ...answer, data: { ...(answer.data as Rooms), payload: { ...(answer.data as Rooms).payload, items: (answer.data as Rooms).payload.items.map(renamed) } } };
        if (path === "/v1/management/rooms/{id}") return { ...answer, data: { ...(answer.data as object), payload: renamed((answer.data as { payload: { id: string } }).payload) } };
        return answer;
      }) as never);
    } });
    await sees(() => expect([rows("Documents"), rows("Files")]).toEqual([["The Peak on Sunday"], FILES]));
    await act(async () => root.unmount());
    vi.restoreAllMocks();
    vi.resetModules();
  }
  root = createRoot(box);
});

test("a file of a room opens at its own page", async () => {
  await open("room", "room-hikers");
  await sees(() => expect(["Documents", "Files"].map((name) => [...section(name)!.querySelectorAll("a")].map((l) => l.getAttribute("href")))).toEqual([["/documents/doc-hill"], ["/files/came-0", "/files/file-trail", "/files/came-2", "/files/file-view", "/files/came-4", "/documents?tab=files&room=room-hikers"]]));
});

test("plans that cannot be read say so where what is coming would stand, on a room's page and a person's", async () => {
  const unread = (m: Awaited<ReturnType<typeof modules>>) => {
    const get = m.client.api.GET.bind(m.client.api) as (...asked: unknown[]) => unknown;
    vi.spyOn(m.client.api, "GET").mockImplementation((async (path: string, asked: { params?: { query?: { since?: string } } }) => (asked?.params?.query?.since && path === "/v1/graph/threads" ? { data: { outcome: "unavailable", when: await now(), payload: null }, response: new Response() } : get(path, asked))) as never);
  };
  for (const [page, id] of [["room", "room-hikers"], ["person", "person-theo"]] as const) {
    await open(page, id, { before: unread });
    await sees(() => expect(all(".note.bad span")).toEqual(["Events can't be read right now."]));
    await act(async () => root.unmount());
    vi.restoreAllMocks();
    vi.resetModules();
  }
  root = createRoot(box);
});

test("who is in a room shows under its name, and leads to the list of them", async () => {
  await open("room", "room-hikers");
  await sees(() => expect(box.querySelector(".who-here")).not.toBeNull());
  expect(box.querySelector(".who-here")!.getAttribute("aria-label")).toBe("Who is here: You, Mei, Ravi, and Theo");
  await act(async () => box.querySelector<HTMLButtonElement>(".who-here")!.click());
  expect([document.activeElement?.tagName, document.activeElement?.textContent]).toEqual(["H2", "People"]);
});

const STATISTICS = "/v1/presence/statistics";
const stat = () => box.querySelector(".stat")?.textContent ?? "";
test("how somebody spent their days is summed for a week or for thirty, and a day that was not seen is an empty column", async () => {
  await open("person", "person-you");
  await sees(() => expect(box.querySelectorAll(".stat-days li").length).toBe(7));
  expect(stat()).toMatch(/At home\d+ hOut\d+ h.*Flat 12.*Trips\d+Longest stay.*Most time withTheo/);
  // Each part is there on a day that was seen whole, however short it was.
  expect([...box.querySelectorAll(".stat-days li")].map((day) => day.querySelectorAll("i[class]").length)).toEqual([0, 3, 3, 3, 3, 3, 3]);
  expect(stat()).toContain("Some of this time can't be read.");
  expect(stat()).not.toContain("with nothing for");
  // Each linked place row is itself the link, including its duration and bar.
  const placeLink = box.querySelector(".stat-bars a.stat-bar")!;
  expect([placeLink.querySelector("span")?.textContent, placeLink.querySelector("b") !== null, placeLink.querySelector("i") !== null]).toEqual(["Flat 12", true, true]);
});

test("a room that is not there has a heading of its own", async () => {
  await open("room", "room-unknown");
  await sees(() => expect(all("h1")).toEqual(["This room is not there for you."]));
});

test("what is not known of somebody's time is left out, and never told as nothing", async () => {
  const none = (p: { items: any[] }) => ({ complete: true, items: p.items.map((i) => ({ ...i, home_seconds: null, places: [], trips: 0, travel_seconds: 0, longest: null, company: [], days: i.days.map((d: object) => ({ ...d, home_seconds: null, travel_seconds: 0 })) })) });
  await open("person", "person-theo", { real: true, before: instead({ [STATISTICS]: none }) });
  await sees(() => expect(stat()).toContain("At a place"));
  // Their own home may be among it.
  expect(stat()).not.toMatch(/Out|At home|On the way|Places|Trips|Longest|Usually|Most time/);
});

test("of somebody whose days nobody could see there is no such part at all", async () => {
  await open("person", "person-theo", { real: true, before: instead({ [STATISTICS]: () => ({ items: [] }) }) });
  await sees(() => expect(all("h1")).toEqual(["Theo"]));
  expect(box.querySelector(".stat")).toBe(null);
});

test("somebody met only in rooms that are not of the primary group is shown, and Nora is not offered to be asked about them", async () => {
  const of = (primary: boolean) => instead({ "/v1/management/rooms": (p: { items: any[] }) => ({ items: p.items.map((r, i) => ({ ...r, unit_primary: primary && !i })) }) });
  await open("person", "person-theo", { real: true, before: of(true) });
  expect(all(".top button")).toEqual(["Ask Nora about them"]);
  await act(async () => root.unmount());
  vi.resetModules();
  await open("person", "person-theo", { real: true, before: of(false) });
  expect([all("h1"), all(".top button")]).toEqual([["Theo"], []]);
});
