import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, test, vi } from "vitest";
import { q } from "../api/queries";
import { useManages } from "./session";

const Said = () => <>{String(useManages())}</>;

test("Manage is offered only to somebody of whom Nora says that they look after something", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const says = async (items: unknown[] | null) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, queryFn: () => Promise.reject(new Error()), staleTime: Infinity } } }), box = document.createElement("div");
    client.setQueryData(q.places.queryKey, { payload: items && { items } } as never);
    await act(async () => createRoot(box).render(<QueryClientProvider client={client}><Said /></QueryClientProvider>));
    return box.textContent;
  };
  expect([await says([{ id: "place" }]), await says([]), await says(null)]).toEqual(["true", "false", "false"]);
});
