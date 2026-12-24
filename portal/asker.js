// Asks Nora who is signed in while the app is still on its way, so that a page waits for the slower of the two and not for one after the other.
// src/api/early.ts takes the answer in place of the app's own first question. Where nobody has to be signed in, nothing is asked.
if (!/^\/(sign-in|approve|privacy|terms|self-service)(\/|$)/.test(location.pathname)) try {
  const path = "/v1/management/identities?limit=1";
  globalThis.noraAsked = { path, at: Date.now(), turn: localStorage.getItem("nora/turn"), answer: fetch(path, { credentials: "same-origin", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(20_000) }) };
  globalThis.noraAsked.answer.catch(() => {});
} catch { /* the app asks by itself */ }
