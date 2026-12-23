import { afterEach, expect, test, vi } from "vitest";
import { api } from "../api/client";
import { session } from "../shell/session";
import { change, music, type Music } from "./data";

afterEach(() => void vi.restoreAllMocks());

test("a song that was added unheard and is seen on the list is a new one when it is added again", async () => {
  session.set({ ...session.get(), sure: true, person: "person-you" });
  const ids: string[] = [], list = { unit: "u", now: null, next: [{ id: "e", song: "s" }] } as unknown as Music;
  vi.spyOn(api, "POST").mockImplementation((async (_: string, { body }: { body: { id: string } }) => { ids.push(body.id); throw new TypeError("lost"); }) as never);
  vi.spyOn(api, "GET").mockResolvedValue({ data: { outcome: "ok", when: "w", payload: { items: [list] } }, response: new Response() } as never);
  const add = () => change("u", { kind: "add", subject: "s" }).catch(() => null);
  await add();
  await add();
  await (music.list("u").queryFn as () => Promise<unknown>)();
  await add();
  expect(ids.map((id) => ids.indexOf(id))).toEqual([0, 0, 2]);
});
