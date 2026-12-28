import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { expect, test, vi } from "vitest";
import { Unavailable, Unserved } from "../api/client";
import { q } from "../api/queries";
import { useManageNamed, useManages } from "./session";

const Said = () => <>{[useManages(), useManageNamed()].join()}</>;
/** What it says, and then it is taken down again. */
async function read(page: ReactNode) {
  const box = document.createElement("div"), root = createRoot(box);
  await act(async () => root.render(page));
  const text = box.textContent;
  await act(async () => root.unmount());
  return text;
}

test("the control panel is offered only to somebody of whom Nora says that they look after something", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const says = async (items: unknown[] | null) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, queryFn: () => Promise.reject(new Error()), staleTime: Infinity } } });
    client.setQueryData(q.places.queryKey, { payload: items && { items } } as never);
    return read(<QueryClientProvider client={client}><Said /></QueryClientProvider>);
  };
  expect([await says([{ id: "place" }]), await says([]), await says(null)]).toEqual(["true,true", "false,false", "false,false"]);
});

test("while Nora cannot say it stays in the menu, but not where she has no such thing or was not heard yet", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const after = async (why: Error | null) => {
    const client = new QueryClient();
    client.setQueryDefaults(q.places.queryKey, { retry: false, enabled: false });
    if (why) await client.fetchQuery({ queryKey: q.places.queryKey, queryFn: () => Promise.reject(why), networkMode: "always" }).catch(() => {});
    return read(<QueryClientProvider client={client}><Said /></QueryClientProvider>);
  };
  expect([await after(new Unavailable()), await after(new Unserved()), await after(null)]).toEqual(["false,true", "false,false", "false,false"]);
});
