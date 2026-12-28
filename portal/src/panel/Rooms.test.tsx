import { act } from "react";
import { expect, test, vi } from "vitest";
import type { Place, Statement } from "../api/managed";
import type { Effects } from "../api/panel";
import { at, box, button, choose, controls, gone, main, open, press, proven, sees, type } from "./inTest";

const one = (item: string, more: Parameters<typeof open>[1] = {}) => open("rooms", { item, until: "h1 ~ *, .cp-top, .cp-give, form", ...more });
const row = (name: string) => [...main().querySelectorAll(".cp-line")].find((l) => l.querySelector("b")!.textContent === name)!;
const field = (name: string) => row(name).querySelector<HTMLInputElement>("input")!;
const flips = (name: string) => row(name).querySelector("[role=switch]");
/** What was chosen and is not saved yet, with what follows from it. */
const bar = () => main().querySelector(".cp-saves");
const lines = () => [...bar()!.querySelectorAll("li")].map((l) => l.textContent);
const refused = () => main().querySelector("[role=alert]")?.textContent;
const asked = () => document.querySelector("[role=alertdialog]");
const besides = () => [...asked()!.querySelectorAll(".cp-also li")].map((l) => l.textContent);
const save = async () => { await sees(() => expect(button(main(), "Save")!.disabled).toBe(false)); await press(button(main(), "Save")); };
const stands = () => main().querySelector(".cp-top .st")?.textContent;
/** What was sent to Nora about groups, servers and rooms. */
async function watched() {
  const { api } = await import("../api/client"), post = vi.spyOn(api, "POST");
  return () => post.mock.calls.filter(([path]) => String(path) === "/v1/management/operations").map(([, init]) => (init as { body: Record<string, unknown> }).body);
}
const NONE: Effects = { digest: "nothing", new_people: 0, others_can_join: false, gained: [], lost: [], anyone_loses: [], listed_people_lose: 0, home_room: false, room_count: 0, history_stays: false };
/** Nora answering each change with something else. */
async function answers(...each: object[]) {
  const sample = await import("../api/sample/registry"), next = () => each.length > 1 ? each.shift()! : each[0]!;
  vi.doMock("../api/sample/registry", () => ({ ...sample, changeResource: next, moveResource: next, removeResource: next, restoreResource: next, addRoom: next, addUnit: next }));
  vi.resetModules();
  return () => vi.doUnmock("../api/sample/registry");
}

/** The row of the table that goes by a name. */
const roomRow = (name: string) => [...main().querySelectorAll("tbody tr:not([data-group])")].find((row) => row.querySelector("th a")!.textContent === name);

/* the list */

test("each room leads to its own page, what waits for a sign says so, and what was taken away stands apart", async () => {
  await open("rooms", { until: "tbody" });
  expect(roomRow("Flat 12")!.querySelector("a")!.getAttribute("href")).toBe("/panel/rooms/room-flat");
  expect(roomRow("Sunday table")!.textContent).toContain("Waits for a signNothing is recorded or answered there until it is certain that she is wanted there.");
  expect(roomRow("Old flat")).toBeUndefined();
  // What has no such thing as taking in says so, and stands for no value.
  expect([...roomRow("Sunday table")!.querySelectorAll("td")].slice(1).map((td) => td.textContent)).toEqual(Array(3).fill("Doesn't apply"));
  // One body for each server, under its name, which leads to its page. What is in none stands above all of them.
  expect([...main().querySelectorAll("tbody")].map((body) => [body.querySelector("[data-group] a")?.getAttribute("href"), [...body.querySelectorAll("tr:not([data-group]) th a")].map((a) => a.textContent)])).toEqual([
    [undefined, ["Sunday hikers", "Flat 12", "Kyoto in March", "Sunday table"]], ["/panel/rooms/place-crag", ["#general", "#topos", "#lifts", "#summer-trip"]],
  ]);
  expect([...main().querySelectorAll(".cp-rest a")].map((a) => [a.textContent, a.getAttribute("href")])).toEqual([["Old flat", "/panel/rooms/room-old-flat"]]);
  expect([...main().querySelectorAll(".cp-lead a")].map((a) => a.getAttribute("href"))).toEqual(["/panel/rooms/place-friends", "/panel/rooms/new-group", "/panel/rooms/new"]);
});

const narrow = { phone: true, until: ".cp-lines" }, wide = { phone: false, until: "tbody" };
/** The names of the rows, and of what stands above some of them, as they follow each other. */
const listed = (phone: boolean) => (phone ? [...main().querySelectorAll(".cp-rooms .cp-part")].flatMap((part) => [...part.querySelectorAll("h2 a, .cp-entry [data-slot=item-title]")]) : [...main().querySelectorAll(".cp-rooms tbody [data-group] a, .cp-rooms tbody th[scope=row] a")]).map((a) => a.textContent);
/** More channels in the sample's server, so that there are more rooms than a page holds. */
const many = (all: Place[]) => [...all, ...Array.from({ length: 30 }, (_, i): Place => ({ ...all.find((x) => x.id === "room-crag-general")!, id: `room-crag-more-${i}`, name: `#more-${i + 1}` }))];

test.each([wide, narrow])("a page that begins inside a server begins with that server again, and only rooms take up a page (on a phone: $phone)", async (at_) => {
  await open("rooms", { ...at_, places: many });
  // Four rooms in no server and 21 of its channels.
  expect([listed(at_.phone).length, listed(at_.phone)[4], listed(at_.phone).at(-1)]).toEqual([26, "Crag club", "#more-17"]);
  await gone();
  await open("rooms", { ...at_, places: many, search: { page: "2" } });
  expect([listed(at_.phone).slice(0, 2), listed(at_.phone).length]).toEqual([["Crag club", "#more-18"], 14]);
});

const SHUT = (all: Place[]) => [...all, { ...all.find((x) => x.id === "place-crag")!, id: "place-books-nook", name: "Book nook", waiting: { by: { id: "person-you", name: "Ines" }, member_list: true, since: "2026-12-20T08:00:00Z" } }];
test.each([wide, narrow])("a server without rooms, also one that waits, stays wherever it matches, and is counted as no room (on a phone: $phone)", async (at_) => {
  const found = () => main().querySelector(".cp-find [role=status]")?.textContent;
  await open("rooms", { ...at_, places: SHUT, search: { sort: "name" } });
  expect(listed(at_.phone)).toContain("Book nook");
  await gone();
  await open("rooms", { ...at_, places: SHUT, search: { platform: "discord" } });
  // What is counted is what is there: the server without rooms is no room, and is said too.
  expect([listed(at_.phone).includes("Book nook"), found()]).toEqual([true, "4 rooms, 1 server"]);
  await type(main().querySelector("input[type=search]"), "nook");
  expect([listed(at_.phone), found()]).toEqual([["Book nook"], "1 server"]);
  await gone();
  // Its service can be asked for though no room is on it.
  await open("rooms", { ...at_, places: (all) => all.filter((x) => !x.id.startsWith("room-crag-")), search: { platform: "discord" } });
  expect(listed(at_.phone)).toEqual(["Crag club"]);
});

test.each([wide, narrow])("narrowed to a service, a server still stands above its rooms and its name stands once (on a phone: $phone)", async (at_) => {
  await open("rooms", { ...at_, search: { platform: "discord" } });
  expect(listed(at_.phone)).toEqual(["Crag club", "#general", "#topos", "#lifts", "#summer-trip"]);
  expect(main().querySelector(".cp-rooms")!.textContent!.split("Crag club")).toHaveLength(2);
});

test("where she takes no part yet, or any more, nobody is said to have anything, and no such room is counted", async () => {
  await open("people", { until: ".soul" });
  expect(main().querySelector("thead")!.textContent).not.toMatch(/Sunday table|Old flat/);
  expect(main().querySelector(".note")).toBeNull();
  await gone();
  await open("overview", { until: ".cp-dash" });
  expect(main().querySelector(".top")!.textContent).toContain("2 groups, 7 rooms");
});

test("while the host's file holds the rooms the pages are there to read, say so, and have no control", async () => {
  const { demo } = await import("../api/demo");
  demo.first.set(true);
  await open("rooms", { until: "tbody" });
  expect([main().querySelectorAll(".cp-lead a").length, main().textContent!.includes("Sunday table")]).toEqual([0, false]);
  await gone();
  await one("room-hikers");
  expect([controls(), main().textContent!.includes("Takes inEverything"), main().textContent!.includes("or it is done on Nora's own machine")]).toEqual([[], true, true]);
  await gone();
  await one("new", { until: ".soft" });
  expect([controls(), main().querySelector("form")]).toEqual([[], null]);
  demo.first.set(false);
});

test("whoever has the right but no registry is told that the host's file holds them", async () => {
  // As feat/registry-operations tells it: the action is there and no revision is.
  const sample = await import("../api/sample/registry");
  vi.doMock("../api/sample/registry", () => ({ ...sample, registered: (all: Place[]) => all.filter((p) => !p.waiting && !p.removed).map(({ tool_servers: _, ...p }) => p) }));
  vi.resetModules();
  await one("room-hikers");
  vi.doUnmock("../api/sample/registry");
  expect([controls(), main().textContent!.includes("The file on Nora's own machine holds the groups and rooms, so they are changed there.")]).toEqual([[], true]);
});

test("an address that is nobody's or not theirs says so", async () => {
  await one("room-nowhere", { until: ".soft" });
  await sees(() => expect(main().textContent).toContain("There is no group or room at this address, or it isn't yours to look after."));
});

/* how one is set */

test("what was changed is saved together, and only that is named; before that it is said what follows", async () => {
  await one("room-kyoto");
  await proven();
  const sent = await watched();
  await choose("Takes in", "Everything");
  await press(flips("Writes by herself"));
  await type(field("What it is for"), "Trains and temples");
  expect(lines()).toEqual(["From now on she keeps everything that is said there.", "Sunday hikers is no longer the room she writes in by herself."]);
  expect(sent()).toEqual([]);
  await save();
  await sees(() => expect(main().querySelector(".cp-saved")!.textContent).toBe("Saved"));
  expect(sent()).toEqual([{ id: expect.any(String), kind: "change_resource", subject: "room-kyoto", revision: "p0", set: { ambient: true, purpose: "Trains and temples", proactive: true, home_room: true } }]);
  await gone();
  await one("room-hikers");
  expect(flips("Writes by herself")!.getAttribute("aria-checked")).toBe("false");
}, 15_000);

test("what is chosen back to how it was is no change, and leaving it asks nothing of Nora", async () => {
  await one("room-kyoto");
  const sent = await watched();
  await press(flips("Writes by herself"));
  expect(bar()).not.toBeNull();
  await press(flips("Writes by herself"));
  expect(bar()).toBeNull();
  await type(field("What she calls it"), "Japan");
  await press(button(main(), "Leave it as it is"));
  expect([field("What she calls it").value, bar(), sent()]).toEqual(["", null, []]);
});

test("a room of a server follows it until it has a setting of its own, and can follow again", async () => {
  await one("room-crag-topos");
  await proven();
  const sent = await watched();
  expect([row("Takes in").textContent, row("May use").textContent]).toEqual([expect.stringContaining("As its server: What is said to her"), expect.stringContaining("As its server: Weather, Places")]);
  await choose("Takes in", "What is said to her");
  await press(row("May use").querySelector("[role=checkbox]"));
  await sees(() => expect(row("May use").querySelectorAll("label")).toHaveLength(6));
  await press([...row("May use").querySelectorAll("label")].find((l) => l.textContent === "Music")!.querySelector("[role=checkbox]"));
  await save();
  await sees(() => expect(main().querySelector(".cp-saved")!.textContent).toBe("Saved"));
  expect(sent()[0]!.set).toEqual({ ambient: false, tools: ["Music", "Places", "Weather"] });
  await choose("Takes in", "As its server: What is said to her");
  await save();
  await sees(() => expect(sent()[1]?.set).toEqual({ ambient: null }));
}, 15_000);

test("a name that is another's is refused by its reason and what was typed stays, and so it does where somebody was first", async () => {
  await one("room-kyoto");
  await proven();
  const sent = await watched();
  await type(field("What she calls it"), "Flat 12");
  await save();
  await sees(() => expect(refused()).toBe("Something else is called that already. Choose another name."));
  await type(field("What she calls it"), "Japan");
  (await import("../api/demo")).demo.next.set("first");
  await save();
  await sees(() => expect(refused()).toBe("Nothing was saved, for somebody else was first."));
  // What is meant stands in the field, so what holds is said beside it.
  await sees(() => expect([field("What she calls it").value, bar()!.querySelector("[role=status]")!.textContent]).toEqual(["Japan", "Somebody else changed this meanwhile.“What she calls it” is “What Theo wrote” now."]));
  await overThem();
  await sees(() => expect([main().querySelector(".cp-saved")!.textContent, refused(), sent().map((b) => b.revision)]).toEqual(["Saved", undefined, ["p0", "p0", "p1"]]));
}, 15_000);

const overThem = () => press(button(main(), "Save mine all the same"));
/** What somebody else changes in a room while this page is open on it. */
async function meanwhile(subject: string, set: object) {
  const { registered, changeResource } = await import("../api/sample/registry"), { standing } = await import("../api/sample/manage"), { announce } = await import("../api/sample/state");
  await act(async () => { changeResource({ kind: "change_resource", subject, revision: registered(standing.places()).find((x) => x.id === subject)!.revision!, set }); announce("manage"); });
}

test("what somebody else changed after one had begun is told before anything is saved over it, and what holds with it", async () => {
  await one("room-kyoto");
  await proven();
  const sent = await watched();
  await type(field("What it is for"), "Trains and temples");
  await choose("Takes in", "Everything");
  await meanwhile("room-kyoto", { purpose: "Only the hotel", location_disclosure: true });
  await sees(() => expect(bar()!.querySelector("[role=status]")!.textContent).toBe("Somebody else changed this meanwhile.“What it is for” is “Only the hotel” now."));
  // It is what stood when one began that counts, however much is typed after that.
  await type(field("What it is for"), "Trains and temples, and tea");
  await type(field("What it is for"), "Trains and temples");
  expect(bar()!.querySelector("[role=status]")!.textContent).toContain("Somebody else changed this meanwhile.");
  // What nobody touched here stands as it is now, and there is no plain way to save any more.
  expect([row("Where people are").textContent, field("What it is for").value, button(main(), "Save"), sent()]).toEqual([expect.stringContaining("May be told"), "Trains and temples", undefined, []]);
  await overThem();
  await sees(() => expect(main().querySelector(".cp-saved")!.textContent).toBe("Saved"));
  expect(sent().map(({ revision, set }) => [revision, set])).toEqual([["p1", { purpose: "Trains and temples", ambient: true }]]);
}, 15_000);

test("where somebody else changed another thing of it that is said too, and where it was the very same nothing is left to save", async () => {
  await one("room-kyoto");
  await type(field("What it is for"), "Trains");
  await meanwhile("room-kyoto", { ambient: true });
  await sees(() => expect(bar()!.querySelector("[role=status]")!.textContent).toBe("Somebody else changed something else here meanwhile. It is shown as it is now."));
  await meanwhile("room-kyoto", { purpose: "Trains" });
  await sees(() => expect([bar(), field("What it is for").value]).toEqual([null, "Trains"]));
}, 15_000);

test("what a room takes from its server again is told as what it opens", async () => {
  await meanwhile("place-crag", { location_disclosure: true, ambient: true });
  await meanwhile("room-crag-topos", { location_disclosure: false, ambient: false });
  await one("room-crag-topos");
  await choose("Where people are", "As its server: May be told");
  expect(lines()).toEqual(["She may then say there where its people are."]);
  await choose("Takes in", "As its server: Everything");
  expect(lines()).toEqual(["From now on she keeps everything that is said there.", "She may then say there where its people are."]);
}, 15_000);

test("while a change is on its way nothing can be typed over it", async () => {
  await one("room-kyoto");
  await proven();
  (await import("../api/demo")).demo.next.set("slow");
  await type(field("What it is for"), "Trains");
  await press(button(main(), "Save"));
  await vi.waitFor(() => expect(bar()?.querySelector(".cp-noted")).toBeTruthy(), { timeout: 4_000, interval: 10 });
  expect([field("What it is for").readOnly, flips("Writes by herself")!.getAttribute("aria-readonly"), bar()!.querySelectorAll("button").length]).toEqual([true, "true", 0]);
  await sees(() => expect([main().querySelector(".cp-saved")!.textContent, field("What it is for").readOnly]).toEqual(["Saved", false]));
}, 15_000);

test("whoever looks after one group sees what takes the whole of Nora, and who may change it, without a control", async () => {
  await one("room-hikers", { oneGroup: true });
  expect(["Where people are", "May use"].map((name) => [row(name).querySelector("[role=combobox], [role=checkbox]"), row(name).textContent!.includes("Changed by whoever may manage every room of this Nora.")])).toEqual([[null, true], [null, true]]);
  expect([!!flips("Writes by herself"), [...main().querySelectorAll(".cp-acts b")].map((b) => b.textContent)]).toEqual([true, ["Remove it"]]);
});

test("a change that is stored and not in force yet is said to be so, and is not asked for again", async () => {
  const back = await answers({ outcome: "incomplete", subject: "room-kyoto" });
  await one("room-kyoto");
  back();
  await proven();
  const sent = await watched();
  await type(field("What she calls it"), "Japan");
  await save();
  await sees(() => expect(main().querySelector(".cp-saved")!.textContent).toBe("SavedNora has stored it. It counts in a moment."));
  expect([refused(), sent().length]).toEqual([undefined, 1]);
}, 15_000);

/* what follows from more than was asked for */

test("what a change does besides is told by Nora before it is made, and the very same is then meant by the same id", async () => {
  await one("place-crag");
  await proven();
  const sent = await watched();
  await press(button(main(), "Remove"));
  await sees(() => expect(asked()!.textContent).toContain("She records nothing, answers nobody and sends nothing in any of its rooms any more, reminders included."));
  await press(button(asked()!, "Remove"));
  await sees(() => expect(besides()).toEqual(["3 rooms of the server go with it.", "That anyone there may talk with her ends."]));
  expect(stands()).toBe("She takes part");
  await press(button(asked()!, "Remove"));
  await sees(() => expect(stands()).toBe("Removed"));
  const [first, second] = sent();
  expect([first!.confirmed, second]).toEqual([undefined, { ...first, confirmed: expect.stringMatching(/^[0-9a-f]+$/) }]);
}, 15_000);

test("a yes is for just what was told: where that became something else meanwhile it is told anew, and only the last is confirmed", async () => {
  const back = await answers({ reason: "unconfirmed", effects: { ...NONE, digest: "one", listed_people_lose: 1 } }, { reason: "unconfirmed", effects: { ...NONE, digest: "two", listed_people_lose: 2 } }, { subject: "room-old-flat", revision: "p1" });
  await one("room-old-flat");
  back();
  await proven();
  const sent = await watched();
  await press(button(main(), "Bring back"));
  await sees(() => expect([asked()!.querySelector("[role=status]"), besides()]).toEqual([null, ["1 person loses what the member list gave them there."]]));
  await press(button(asked()!, "Bring back"));
  await sees(() => expect([asked()!.querySelector("[role=status]")?.textContent, besides()]).toEqual(["This has changed since you were asked. Look at it once more.", ["2 people lose what the member list gave them there."]]));
  await press(button(asked()!, "Bring back"));
  await sees(() => expect(asked()).toBeNull());
  expect([sent().map((s) => s.confirmed), new Set(sent().map((s) => s.id)).size]).toEqual([[undefined, "one", "two"], 1]);
}, 15_000);

test("where nobody can tell how many are new it is said, and never that nobody is", async () => {
  const back = await answers({ reason: "unconfirmed", effects: { ...NONE, new_people: null, others_can_join: null } });
  await one("room-old-flat");
  back();
  await proven();
  await press(button(main(), "Bring back"));
  await sees(() => expect(besides()).toEqual(["Nobody can tell how many of the people there are new to Friends. All of them share what this group shares.", "Nobody can tell whether others can join it by themselves."]));
  await press(button(asked()!, "Leave it as it is"));
  await sees(() => expect(asked()).toBeNull());
  expect(stands()).toBe("Removed");
});

test("each thing that follows has a sentence of its own", async () => {
  const back = await answers({ reason: "unconfirmed", effects: { ...NONE, new_people: 2, others_can_join: true, gained: ["view", "manage_rooms"], lost: ["speak"], anyone_loses: ["speak", "view"], listed_people_lose: 3, home_room: true } });
  await one("room-old-flat");
  back();
  await proven();
  await press(button(main(), "Bring back"));
  await sees(() => expect(besides()).toEqual([
    "2 people who are new to Friends come in with it, and share what this group shares.", "Others can join it without anybody letting them in.", "What was given for all of Friends then holds here too: Look, Look after groups and rooms.", "What was given for all of Friends no longer holds here: Talk.", "That anyone there may talk with her ends.", "That anyone may look in ends.", "3 people lose what the member list gave them there.", "Friends then has no room that she writes in by herself.",
  ]));
});

test("a room goes into another group once it was read what that means, and its history stays where it was", async () => {
  await one("room-books");
  await proven();
  // Nobody may look in there who could not before, and nobody was shut out of the one it leaves.
  vi.spyOn((await import("../api/sample/manage")).standing, "among").mockReturnValue([]);
  await choose("To which group", "Friends");
  await press(button(main(), "Move"));
  await sees(() => expect(besides()[0]).toBe("What was said there stays with Book circle."));
  await press(button(asked()!, "Move"));
  await sees(() => expect(main().querySelector("aside")!.textContent).toContain("InFriends"));
}, 15_000);

test.each([
  ["room-flat", "Book circle", "Somebody who is shut out of this group would not be shut out of the other. Shut them out there first."],
  ["room-books", "Friends", "Somebody of the other group could then read what was said there, which they can't now. So Nora doesn't move it."],
])("Nora moves %s to %s for nobody whom that would let in, and says why", async (id, to, why) => {
  await one(id);
  await proven();
  await choose("To which group", to);
  await press(button(main(), "Move"));
  await sees(() => expect(refused()).toBe(why));
  expect(asked()).toBeNull();
}, 15_000);

test("a channel goes only with its server, and her main group is never taken away", async () => {
  await one("room-crag-topos");
  expect([...main().querySelectorAll(".cp-acts b")].map((b) => b.textContent)).toEqual(["Remove it"]);
  await gone();
  await one("place-friends");
  expect([main().querySelector(".cp-acts"), main().textContent!.includes("it is never removed")]).toEqual([null, true]);
  await gone();
  // A group with rooms in it says what is in the way, and has no button for it.
  await one("place-books");
  expect(main().querySelector(".cp-acts")!.textContent).toBe("Remove itOnly a group without rooms can be removed.");
});

/* one that is added */

test("a room is added by its id, waits for a sign from inside, and takes part once that came", async () => {
  await one("new");
  await proven();
  const sent = await watched();
  await choose("Where it is", "Telegram");
  const id = [...main().querySelectorAll("label")].find((l) => l.textContent === "Its id")!.htmlFor, native = document.getElementById(id)!;
  await type(native, "123");
  await press(button(main(), "Add it"));
  expect([refused(), sent(), document.activeElement === native]).toEqual(["That is no id of a room on Telegram.", [], true]);
  await type(native, " -1001234567890 ");
  await press(button(main(), "Add it"));
  await sees(() => expect(asked()?.textContent).toContain("Add this to Friends?Nobody can tell"));
  await press(button(asked()!, "Add it"));
  await sees(() => expect(at.went).toEqual(["/panel/rooms/room-made-1"]));
  expect(sent().map(({ id: _, ...rest }) => rest)).toEqual([{ kind: "add_room", platform: "telegram", native_id: "-1001234567890", unit: "place-friends" }, { kind: "add_room", platform: "telegram", native_id: "-1001234567890", unit: "place-friends", confirmed: expect.stringMatching(/^[0-9a-f]+$/) }]);
  await gone();
  await one("room-made-1");
  expect([stands(), box.querySelector(".cp-say")!.textContent]).toEqual(["Waits for a sign", expect.stringContaining("@nora !!! register this room to the Friends group")]);
  expect(main().querySelector(".cp-line")).toBeNull();
  const { signInside } = await import("../api/sample/registry"), { announce } = await import("../api/sample/state");
  await act(async () => { signInside("room-made-1"); announce("manage"); });
  await sees(() => expect([stands(), !!row("Takes in")]).toEqual(["She takes part", true]));
}, 20_000);

test("a server that waits is told by its member list alone, for no word in a channel is about all of it", async () => {
  await one("place-crag", { places: (all) => all.map((p) => (p.id === "place-crag" ? { ...p, waiting: { since: "2026-12-28T06:00:00Z", by: { id: "person-theo", name: "Theo" }, member_list: true } } : p)) });
  expect([main().querySelector(".cp-say"), main().textContent!.includes("once the member list of Discord shows whoever added it")]).toEqual([null, true]);
});

test("where she is already, or where nobody may say that she is, the reason is told", async () => {
  const back = await answers({ reason: "already_registered" }, { reason: "no_such_place" });
  await one("new");
  back();
  await proven();
  await choose("Where it is", "Telegram");
  await type(main().querySelector(".cp-native"), "-1001234567890");
  await press(button(main(), "Add it"));
  await sees(() => expect(refused()).toBe("She has this one already, or it waits for its sign."));
  await press(button(main(), "Add it"));
  await sees(() => expect(refused()).toContain("Nora finds no place by this id."));
});

test("a group is added by its name, and one without a name is not asked for", async () => {
  await one("new-group");
  await proven();
  const sent = await watched();
  await press(button(main(), "Add a group"));
  expect([refused(), sent()]).toEqual(["A group needs a name.", []]);
  await type(main().querySelector("form input"), "Readers");
  await press(button(main(), "Add a group"));
  await sees(() => expect(at.went).toEqual(["/panel/rooms/place-made-1"]));
});

test("sent again after no answer it is the same one, and not a second room", async () => {
  await one("new-group");
  await proven();
  const { api } = await import("../api/client"), real = api.POST.bind(api) as (...of: unknown[]) => Promise<unknown>;
  const post = vi.spyOn(api, "POST").mockImplementationOnce((async (...of: unknown[]) => { await real(...of); throw new TypeError("no line"); }) as never);
  await type(main().querySelector("form input"), "Readers");
  await press(button(main(), "Add a group"));
  await sees(() => expect(refused()).toBe("Nora did not answer. Try again."));
  await press(button(main(), "Add a group"));
  await sees(() => expect(at.went).toEqual(["/panel/rooms/place-made-1"]));
  const ids = post.mock.calls.map(([, init]) => (init as { body: { id: string } }).body.id);
  expect(new Set(ids).size).toBe(1);
  expect((await import("../api/sample/manage")).standing.places().filter((p) => p.name === "Readers")).toHaveLength(1);
});

test("where Nora wrote down that she could not, that is over, and the same asked again is a new one", async () => {
  const back = await answers({ outcome: "unavailable" }, { subject: "place-made-1" });
  await one("new-group");
  back();
  await proven();
  const sent = await watched();
  await type(main().querySelector("form input"), "Readers");
  await press(button(main(), "Add a group"));
  await sees(() => expect(refused()).toBe("Nora did not answer. Try again."));
  await press(button(main(), "Add a group"));
  await sees(() => expect(sent()).toHaveLength(2));
  expect([sent()[0]!.id === sent()[1]!.id, sent().map((b) => b.name)]).toEqual([false, ["Readers", "Readers"]]);
});

test("where no answer came nobody knows what became of it, so the same is asked again by the same id", async () => {
  await one("new-group");
  await proven();
  const { api } = await import("../api/client"), sends = api.POST, sent: Record<string, unknown>[] = [];
  let lost = true;
  vi.spyOn(api, "POST").mockImplementation(((path: string, init: { body: Record<string, unknown> }) => {
    if (path !== "/v1/management/operations") return (sends as never as (path: string, init: object) => unknown)(path, init);
    sent.push(init.body);
    if (lost) { lost = false; return Promise.reject(new TypeError("no line")); }
    return (sends as never as (path: string, init: object) => unknown)(path, init);
  }) as never);
  await type(main().querySelector("form input"), "Readers");
  await press(button(main(), "Add a group"));
  await sees(() => expect(refused()).toBe("Nora did not answer. Try again."));
  await press(button(main(), "Add a group"));
  await sees(() => expect(sent).toHaveLength(2));
  expect(sent[0]).toEqual(sent[1]);
});

/** A Nora who takes no words said inside a room yet. */
async function deaf() {
  const sample = await import("../api/sample/registry");
  vi.doMock("../api/sample/registry", () => ({ ...sample, registered: (all: Place[]) => sample.registered(all).map(({ words_inside: _, ...p }) => p) }));
  vi.resetModules();
  return () => vi.doUnmock("../api/sample/registry");
}
test("where she takes no words said in a room nobody is told to say them, and what waits says what for", async () => {
  const back = await deaf();
  await one("new");
  expect([box.querySelector(".cp-say"), [...main().querySelectorAll("h2")].map((h) => h.textContent)]).toEqual([null, ["By its id"]]);
  await gone();
  const waits = (member_list: boolean) => one("room-hikers", { places: (all) => all.map((p) => (p.id === "room-hikers" ? { ...p, waiting: { since: "2026-12-28T06:00:00Z", by: { id: "person-theo", name: "Theo" }, member_list } } : p)) });
  await waits(true);
  expect([box.querySelector(".cp-say"), main().querySelector(".cp-give")!.textContent]).toEqual([null, expect.stringMatching(/She takes part by herself once the member list of \w+ shows whoever added it\.$/)]);
  await gone();
  await waits(false);
  expect([box.querySelector(".cp-say"), main().querySelector(".cp-give")!.textContent]).toEqual([null, expect.stringContaining("this Nora can't take it yet")]);
  await gone();
  back();
});

/* who is there */

test("a room tells who is there, apart who would be let in, and where its list cannot be read that this is not known", async () => {
  const { standing } = await import("../api/sample/manage"), jonas = ["view", "speak"].map((action) => ({ subject: { id: "person-jonas", name: "Jonas" }, resource: "place-friends", action, effect: "allow", sources: [{ kind: "authored", resource: null }], since: "2026-12-01T08:00:00Z", in_force: true, revision: "r" }) as unknown as Statement);
  standing.on = (resource) => (resource === "place-friends" ? jonas : []);
  const opened = async (id: string) => {
    if (box?.isConnected) await gone();
    await one(id, { until: ".there section" });
    return [...main().querySelectorAll(".there section")].map((s) => [s.querySelector("h2")!.textContent, [...s.querySelectorAll("li")].map((li) => li.textContent), s.querySelector("p")?.textContent]);
  };
  expect(await opened("room-flat")).toEqual([["Who is there", ["You", "Bo", "Lin", "Theo"], undefined], ["Let in, but not there", ["Jonas"], undefined]]);
  expect((await opened("room-crag-lifts"))[0]).toEqual(["Who is in Crag club", ["You", "Ada", "Jonas", "Mei", "Theo", "Tobias", "Somebody"], undefined]);
  expect(await opened("room-kyoto")).toEqual([["Who is there", [], "Nora can't tell who is there."], ["Let in, not known if there", ["Jonas"], undefined]]);
}, 20_000);
