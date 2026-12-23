import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, test, vi } from "vitest";
import { Unavailable, Unserved } from "../api/client";
import { proposed } from "../api/proposed";
import * as merged from "../api/sample/merged";
import { people } from "../api/sample/common";
import { sampleThreads } from "../api/sample/threads";
import { matching, useNamed, useRecord } from "./records";
import { present } from "./session";

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test("a document is found by its id and by the short form that Nora's links and cards use, and nothing else is", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  present({ person: people.you, operator: false });
  const list = merged.documents(), id = crypto.randomUUID(), short = id.replaceAll("-", "").slice(0, 12);
  vi.spyOn(merged, "documents").mockReturnValue({ ...list, payload: { ...list.payload!, items: [{ ...list.payload!.items[0]!, id }] } });
  const One = ({ of }: { of: string }) => <i>{useRecord("document", of).record?.name ?? "none"}</i>;
  const box = document.createElement("div"), root = createRoot(box);
  await act(async () => root.render(<QueryClientProvider client={new QueryClient()}><One of={id} /><One of={short} /><One of={short.slice(0, 8)} /></QueryClientProvider>));
  await vi.waitFor(() => act(async () => expect([...box.children].map((e) => e.textContent)).toEqual(["The Peak on Sunday", "The Peak on Sunday", "none"])));
  await act(async () => root.unmount());
});

test("what is called just as it was typed comes first, then what begins so, then what only has it somewhere", () => {
  const all = ["Print night at Mei's studio", "Remeinder", "Mei's studio", "Mei"].map((name) => ({ name }));
  expect(matching(all, " mei ").map((r) => r.name)).toEqual(["Mei", "Mei's studio", "Print night at Mei's studio", "Remeinder"]);
  expect(matching([{ name: "Dinner", note: "Thread" }, { name: "Thread and needle" }, { name: "Music" }], "thread").map((r) => r.name)).toEqual(["Thread and needle", "Dinner"]);
});

test("while no route gives the people, those of the threads and of the map are found, each once, and a list without a route is not said to be unread", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  present({ person: people.you, operator: false });
  vi.spyOn(proposed, "people").mockRejectedValue(new Unserved());
  const at = merged.positions(), [some] = at.payload!.items, near = (id: string, name: string | null) => ({ ...some!, person: { id, name } });
  const positions = vi.spyOn(merged, "positions").mockReturnValue({ ...at, payload: { ...at.payload!, items: [near(people.theo.id, "Theo"), near("only-near", "Noor"), near("unnamed", null)] } });
  let named!: ReturnType<typeof useNamed>;
  const All = () => { named = useNamed(); return null; };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } }), root = createRoot(document.createElement("div"));
  await act(async () => root.render(<QueryClientProvider client={client}><All /></QueryClientProvider>));
  const found = () => named.known.filter((r) => r.kind === "person").map((r) => r.id).sort();
  const inThreads = new Set(sampleThreads().flatMap((th) => th.people.map((p) => p.id)));
  await vi.waitFor(() => act(async () => expect([found(), named.waits, named.error]).toEqual([[...inThreads, "only-near"].sort(), false, undefined])));
  // Where the read behind them fails, that is said.
  positions.mockImplementation(() => { throw new Unavailable("w"); });
  await act(async () => void client.resetQueries({ queryKey: ["positions"] }));
  await vi.waitFor(() => act(async () => expect([found(), named.error]).toEqual([[...inThreads].sort(), expect.any(Unavailable)])));
  await act(async () => root.unmount());
});
