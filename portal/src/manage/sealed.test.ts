import { expect, test } from "vitest";
import { makeKey, openCode } from "./sealed";

// Closed by `seal` in nora/app/relink.py for the plainest key there is, the number one, so that both ends are held to one form.
const ONE = { kty: "EC", crv: "P-256", d: `${"A".repeat(42)}E`, x: "axfR8uEsQkf4vOblY6RA8ncDfYEt6zOg9KE5RdiYwpY", y: "T-NC4v4af5uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU" };
const ID = "7f0c1a52-0000-4000-8000-000000000001";
const CLOSED = "BEKyc1yIJoq0XezrQaWfqGEDJM0iQPsjGtjrswVHBy2TgiY22VHFwAVcpzUi09FC84Fip740hTE5kh2AA7vd9GCu_P5Sd9cmRU0vtSGzMRowMDixb3RPXtiWaAkIvuq3t9cUKnLtHZYxVlY";

test("what Nora closed opens for the key and the request that it was closed for, and for no other", async () => {
  const own = await crypto.subtle.importKey("jwk", ONE, { name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"]);
  expect(await openCode(CLOSED, own, ID)).toEqual(["101", "010"]);
  await expect(openCode(CLOSED, own, ID.replace(/1$/, "2"))).rejects.toThrow();
  await expect(openCode(CLOSED, (await makeKey()).own, ID)).rejects.toThrow();
});

test("the half that opens it cannot be taken out of the page", async () => {
  const { own, key } = await makeKey();
  expect(own.extractable).toBe(false);
  expect(key).toMatch(/^B[A-Za-z0-9_-]{86}$/);
});
