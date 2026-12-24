import { expect, test } from "vitest";
import { unitsOf } from "../threads/data";
import { calledRoom, roomNote } from "./rooms";

test("a room of a server is called with it, and any other by its own name alone", () => {
  expect([calledRoom({ name: "#general", server: "Crag club" }), calledRoom({ name: "Flat 12", server: null }), calledRoom({ name: null, server: "Crag club" }, true)])
    .toEqual(["#general in Crag club", "Flat 12", "a room without a name in Crag club"]);
  expect([roomNote({ platform: "discord", server: "Crag club" }), roomNote({ platform: "signal", server: null })]).toEqual(["Crag club, Discord", "Signal"]);
});

test("a group goes by its rooms, and all the rooms of a server by the server once", () => {
  const room = (name: string | null, server: string | null = null) => ({ unit: "u", name, server });
  expect(unitsOf([room("Flat 12"), room("#general", "Crag club"), room("#lifts", "Crag club"), room(null)])).toEqual([{ id: "u", rooms: ["Flat 12", "Crag club"] }]);
});
