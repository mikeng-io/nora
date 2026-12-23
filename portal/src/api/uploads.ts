// Sends the bytes of a file to Nora under a key that this page made, before the message that names it.
import { api, SignedOut } from "./client";
import { sampled } from "./demo";
import { sampleFetch } from "./sample/fetch";

/** The least pace that is waited for, in bytes a second, on top of the time any answer may take. */
const SLOWEST = 40_000, PATIENCE = 60_000;

/** The hash that a file is promised with (RFC 9530). */
async function digest(bytes: ArrayBuffer): Promise<string> {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return `sha-256=:${btoa(String.fromCharCode(...hash))}:`;
}

/** What became of a file. `unavailable` may have arrived: the same bytes are sent again whole under the same key. */
export type Upload = { outcome: "held"; type: string } | { outcome: "large" | "refused" | "broken" | "unavailable" };

export async function upload(person: string, key: string, bytes: ArrayBuffer, left: AbortSignal): Promise<Upload> {
  const signal = AbortSignal.any([left, AbortSignal.timeout(PATIENCE + Math.ceil(bytes.byteLength / SLOWEST) * 1_000)]);
  const { data, error, response } = await api.PUT("/v1/files/blobs/{key}", {
    params: { path: { key }, header: { "Content-Digest": await digest(bytes), "Nora-Person": person } },
    headers: { "Content-Type": "application/octet-stream" }, body: bytes as unknown as string, bodySerializer: (b) => b as unknown as ArrayBuffer,
    // A large file takes longer than any other answer may.
    signal, fetch: sampled ? sampleFetch : (request) => fetch(request),
  });
  const said = (error as { error?: string } | undefined)?.error;
  if (response.status === 401 || said === "different_person") throw new SignedOut();
  if (data?.payload) return { outcome: "held", type: data.payload.media_type };
  if (response.status === 413) return { outcome: "large" };
  if (said === "digest_mismatch") return { outcome: "broken" };
  return { outcome: response.status >= 400 && response.status < 500 ? "refused" : "unavailable" };
}
