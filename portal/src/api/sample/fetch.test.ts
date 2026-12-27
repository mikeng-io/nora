import { expect, test } from "vitest";
import contract from "../../../contract/v1.json";
import { claims } from "./merged";
import { routes, sampleFetch } from "./fetch";
import { sampleState } from "./state";

test("the sample answers only routes that Nora has, by the names she gives them", () => {
  const hers = Object.entries(contract.paths).flatMap(([path, ways]) => Object.keys(ways).map((way) => [way.toUpperCase(), path.replace(/\{[^}]+\}/g, "x")] as const));
  const unknown = routes.filter(([way, path]) => !hers.some(([w, p]) => w === way && path.test(p)));
  // The steps behind the set-up link (docs/design/system/connections.md) are not served yet. Once they are, this fails and the exception goes.
  expect(unknown.map(([way, path]) => `${way} ${path}`)).toEqual([String.raw`POST /^\/v1\/sign-in\/set-up(-passkey|-session)?$/`]);
});

test("a belief called wrong or forgotten is gone from what is read, and the same operation is answered as before", async () => {
  const ids = () => claims().payload!.items.map((c) => c.id);
  const tell = async (id: string, kind: string, subject: string) => {
    const r = await sampleFetch(new Request("http://nora.test/v1/intake/operations", { method: "POST", body: JSON.stringify({ id, kind, unit: "unit-sample", subject }) }));
    const { outcome, payload, step } = (await r.json()) as { outcome?: string; payload?: { reason: string | null }; step?: string };
    return [r.status, outcome ?? step, payload?.reason];
  };
  try {
    const before = ids();
    expect(await tell("one", "dispute", "claim-knee")).toEqual([200, "complete", null]);
    expect(ids()).toEqual(before.filter((id) => id !== "claim-knee"));
    expect(await tell("one", "dispute", "claim-knee")).toEqual([200, "complete", null]);
    expect(await tell("two", "dispute", "claim-knee")).toEqual([200, "rejected", "no_such_claim"]);
    expect(await tell("three", "forget", "claim-knee")).toEqual([403, "second_factor", undefined]);
    sampleState.signedInAgain = true;
    expect(await tell("three", "forget", "claim-knee")).toEqual([200, "complete", null]);
    expect(await tell("four", "forget", "claim-none")).toEqual([200, "rejected", "no_such_claim"]);
  } finally {
    sampleState.hidden.clear();
    sampleState.signedInAgain = false;
  }
});
