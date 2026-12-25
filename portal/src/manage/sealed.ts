// What Nora closes for one browser alone. The half of the key that opens it never leaves the page.
const P256 = { name: "ECDH", namedCurve: "P-256" }, POINT = 65, NONCE = 12;

/** A key pair made for one code: the half that stays, and the half that Nora closes it with. */
export async function makeKey(): Promise<{ own: CryptoKey; key: string }> {
  const { privateKey, publicKey } = await crypto.subtle.generateKey(P256, false, ["deriveBits"]);
  const raw = new Uint8Array(await crypto.subtle.exportKey("raw", publicKey));
  return { own: privateKey, key: btoa(String.fromCharCode(...raw)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "") };
}

/** The rows of the code, dark as 1. What was closed for another key or another request does not open, and throws. */
export async function openCode(sealed: string, own: CryptoKey, id: string): Promise<string[]> {
  const all = Uint8Array.from(atob(sealed.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
  const theirs = await crypto.subtle.importKey("raw", all.slice(0, POINT), P256, false, []);
  const shared = await crypto.subtle.importKey("raw", await crypto.subtle.deriveBits({ name: "ECDH", public: theirs }, own, 256), "HKDF", false, ["deriveKey"]);
  const lock = await crypto.subtle.deriveKey({ name: "HKDF", hash: "SHA-256", salt: new Uint8Array(), info: new TextEncoder().encode(id) }, shared, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
  const code = await crypto.subtle.decrypt({ name: "AES-GCM", iv: all.slice(POINT, POINT + NONCE) }, lock, all.slice(POINT + NONCE));
  return JSON.parse(new TextDecoder().decode(code)) as string[];
}
