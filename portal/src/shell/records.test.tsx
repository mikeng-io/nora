import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, test, vi } from "vitest";
import * as merged from "../api/sample/merged";
import { people } from "../api/sample/common";
import { useRecord } from "./records";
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
