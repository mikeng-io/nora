// The devices that are told when Nora wrote, as her API keeps them, and this one among them.
import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { api, read } from "../api/client";
import { sampled } from "../api/demo";
import type { Act } from "../api/proposed";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { talk } from "../conversation/state";
import { ownStorage } from "../conversation/unsent";
import { withProof } from "./proof";
import { address, calledHere, hush, leaveWords } from "./push";

const DOOR = "/v1/management/operations", KEPT = "rings";

/** Lets this browser be told. It is the same device when it is added again. */
export async function addHere(person: string, endpoint: string): Promise<Act> {
  const done = await withProof(() => submit(DOOR, person, { kind: "add_notified_device", endpoint, label: calledHere() }));
  if (done.outcome === "complete") ownStorage.setItem(KEPT, endpoint);
  // They would rather not show that it is them, so Nora has no address and the browser needs none.
  else if (done.reason === "left") await hush();
  return done as Act;
}

export async function removeOne(person: string, device: { id: string; current: boolean }): Promise<Act> {
  const said = await submit(DOOR, person, { kind: "remove_notified_device", subject: device.id });
  // It is told no more already, which is what was asked for.
  const done: Act = said.reason === "no_such_device" ? { outcome: "complete" } : said;
  if (done.outcome === "complete" && device.current) { ownStorage.removeItem(KEPT); await hush(); }
  return done;
}

/** A browser may be given another address while nobody looks, and then Nora has to hear of it. The worker tells her when it is told itself, which not every browser does. */
async function renew(person: string) {
  const was = ownStorage.getItem(KEPT), now = was && (await address());
  if (!now) return;
  await leaveWords();
  if (now === was) return;
  const device = (await read(api.GET("/v1/management/notified-devices"))).payload?.items.find((d) => d.current);
  const done = device && (await submit(DOOR, person, { kind: "renew_notified_device", subject: device.id, endpoint: now }));
  if (done?.outcome === "complete") ownStorage.setItem(KEPT, now);
}

/** What a page does about notices while it is open: it keeps the address Nora has right, and opens the conversation when one was pressed. */
export function useRings(person: string | undefined) {
  const client = useQueryClient();
  useEffect(() => { if (person && !sampled) void renew(person).catch(() => {}); }, [person]);
  useEffect(() => {
    const on = (e: MessageEvent) => { if (e.data === "talk") { talk.open.set(true); void client.invalidateQueries({ queryKey: q.portalLines.queryKey }); } };
    navigator.serviceWorker?.addEventListener("message", on);
    return () => navigator.serviceWorker?.removeEventListener("message", on);
  }, [client]);
}
