import { expect, test } from "vitest";
import { beyond, called, firstClause, groupName } from "./called";

test.each([
  ["Christmas barbecue on the 27th; Ana said so at 19:42, low confidence, do not conclude.", "Christmas barbecue on the 27th"],
  ["Moved to 19:30 at the pier. Said twice.", "Moved to 19:30 at the pier"],
  ["Mei (host) wants everyone there by nine — she asked on Monday", "Mei (host) wants everyone there by nine"],
  ["聖誕燒烤改咗去二十七號，Ana 喺群組講過兩次，仲未確認", "聖誕燒烤改咗去二十七號"],
  ["  Short\n note ", "Short note"],
])("a note without a name is called by its first clause", (note, name) => { expect(firstClause(note)).toBe(name); });

test("a clause too long for a line is cut between two words, and one without gaps at its width", () => {
  const words = firstClause("everyone who said they would come along to the harbour on the last evening of the year is asked again");
  expect(words).toBe("everyone who said they would come along to the harbour on the last…");
  expect(firstClause("燒".repeat(60))).toBe(`${"燒".repeat(35)}…`);
});

test("a short name goes before the note, and nothing is made up where both are withheld", () => {
  expect([called({ title: "Barbecue", text: "A long note, with more" }), called({ title: "Release 8.0.3", text: "It is built, and waits" }), called({ title: null, text: null })]).toEqual(["Barbecue", "Release 8.0.3", null]);
});

test("without a title it is called by what holds now, and what it says beyond its name is told once", () => {
  const release = { title: null, summary: "It waits for the client.", text: "The build is done; the client has yet to say yes." };
  expect(called(release)).toBe("It waits for the client");
  expect(beyond(release, "It waits for the client")).toEqual([release.text]);
  expect(beyond({ ...release, title: "Release 8.0.3" }, "Release 8.0.3")).toEqual([release.summary, release.text]);
  expect(beyond({ ...release, text: release.summary }, "Release 8.0.3")).toEqual([release.summary]);
  expect(beyond({ text: "Barbecue." }, "Barbecue")).toEqual([]);
});

test("a group of many rooms is called by the first of them and how many more there are", () => {
  expect([["Hikers"], ["Hikers", "Flat 12"], ["Hikers", "Flat 12", "Band", "Books"], []].map((rooms) => groupName({ rooms }))).toEqual(["Hikers", "Hikers, Flat 12", "Hikers, Flat 12 +2", ""]);
});
