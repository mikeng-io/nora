// The browser's own passkey window, and Nora's steps on either side of it. What the device answers goes to Nora and is kept nowhere.
import { api, type Schemas } from "../api/client";
import { sampled } from "../api/demo";
import { sampleDevice } from "../api/sample/device";

/** What the window came to without a passkey. `left`: it was closed, let lapse or had none to offer, which no browser tells apart. `known`: this device has one already. */
export type Without = "left" | "known" | "cannot";
type Answered<R> = { rawId: ArrayBuffer; response: R };

/** Whether this browser can be asked for one at all. */
export const canPasskey = () => sampled || typeof globalThis.PublicKeyCredential?.parseRequestOptionsFromJSON === "function";

const text = (bytes: ArrayBuffer) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
/** Only what Nora asks for, by hand: some password managers answer without the browser's own `toJSON`. */
const written = <R extends object, K extends keyof R & string>({ rawId, response }: Answered<R>, names: K[]) => ({
  id: text(rawId), rawId: text(rawId), type: "public-key" as const,
  response: Object.fromEntries(names.map((name) => [name, text((response[name] ?? new ArrayBuffer(0)) as ArrayBuffer)])) as Record<K, string>,
});

async function asked<T>(window: () => Promise<unknown>, write: (answer: never) => T): Promise<T | Without> {
  try {
    const answer = await window();
    return answer ? write(answer as never) : "left";
  } catch (e) {
    const { name } = (e ?? {}) as Error;
    return name === "NotAllowedError" || name === "AbortError" ? "left" : name === "InvalidStateError" ? "known" : "cannot";
  }
}

/** Asks for one of their passkeys. `away`: Nora did not say what to ask for. Once `signal` says that nobody waits for it, no window opens and one that is open closes. */
export async function showPasskey(signal: AbortSignal): Promise<Schemas["sign_in.passkey-session.request"] | Without | "away"> {
  const { data } = await api.POST("/v1/sign-in/passkey", { body: {} }).catch(() => ({ data: undefined }));
  if (!data) return "away";
  if (signal.aborted) return "left";
  const credential = await asked(
    () => (sampled ? sampleDevice.get() : navigator.credentials.get({ signal, publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(data.options as unknown as PublicKeyCredentialRequestOptionsJSON) })),
    (answer: Answered<AuthenticatorAssertionResponse>) => written(answer, ["clientDataJSON", "authenticatorData", "signature", "userHandle"]),
  );
  return typeof credential === "string" ? credential : { ceremony: data.ceremony, credential };
}

/** Has the device make one, as Nora said in `options`. */
export const makePasskey = (options: object, signal: AbortSignal): Promise<Schemas["PasskeyCreation"] | Without> => asked(
  () => (sampled ? sampleDevice.create() : navigator.credentials.create({ signal, publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options as PublicKeyCredentialCreationOptionsJSON) })),
  (answer: Answered<AuthenticatorAttestationResponse>) => written(answer, ["clientDataJSON", "attestationObject"]),
);
