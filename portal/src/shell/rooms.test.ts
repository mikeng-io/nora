import { expect, test } from "vitest";
import { unitsOf } from "../threads/data";
import { calledRoom, roomNote } from "./rooms";

test("a room of a server is called with it, and any other by its own name alone", () => {
  expect([calledRoom({ name: "#general", server: "Crag club" }), calledRoom({ name: "Flat 12", server: null }), calledRoom({ name: null, server: "Crag club" }, true)])
    .toEqual(["#general in Crag club", "Flat 12", "a room without a name in Crag club"]);
  expect([roomNote({ platform: "discord", server: "Crag club" }), roomNote({ platform: "signal", server: null })]).toEqual(["Crag club, Discord", "Signal"]);
});

test("a group goes by the one name Nora gives it, whatever rooms it has", () => {
  const room = (unit: string, unit_name: string) => ({ unit, unit_name });
  expect(unitsOf([room("friends", "Friends"), room("wedding", "The wedding"), room("friends", "Friends")])).toEqual([{ id: "friends", name: "Friends" }, { id: "wedding", name: "The wedding" }]);
});
