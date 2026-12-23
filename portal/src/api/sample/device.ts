// Stands in for the browser's own passkey window, so that looking at the sample leaves no passkey on anybody's device.
const bytes = (words: string) => new TextEncoder().encode(words).buffer;
const pause = () => new Promise((go) => setTimeout(go, 500));
const made = <R>(response: R) => ({ id: "c2FtcGxl", rawId: bytes("sample"), type: "public-key", response });

export const sampleDevice = {
  async get() {
    await pause();
    return made({ clientDataJSON: bytes("{}"), authenticatorData: bytes("sample"), signature: bytes("sample"), userHandle: bytes("person-you") });
  },
  async create() {
    await pause();
    return made({ clientDataJSON: bytes("{}"), attestationObject: bytes("sample") });
  },
};
