import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, test } from "vitest";
import { demo } from "../api/demo";
import { announce } from "../api/sample/state";
import { useLiveChanges } from "./live";

function Live() {
  useLiveChanges();
  return null;
}

test("what somebody calls wrong about them leaves the graph at once, and other changes let it stay until it is read again", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const client = new QueryClient(), root = createRoot(document.createElement("div"));
  await act(async () => root.render(<QueryClientProvider client={client}><Live /></QueryClientProvider>));
  client.setQueryData(["graph"], "held");
  announce("threads");
  expect([client.getQueryState(["graph"])?.isInvalidated, client.getQueryData(["graph"])]).toEqual([true, "held"]);
  announce("you");
  expect(client.getQueryData(["graph"])).toBeUndefined();
  // Who looks after something in the sample is told other things of her parts.
  client.setQueryData(["health", "parts"], "held");
  demo.manages.set(false);
  expect(client.getQueryState(["health", "parts"])?.isInvalidated).toBe(true);
  demo.manages.set(true);
  await act(async () => root.unmount());
});
