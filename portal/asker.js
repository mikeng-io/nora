// Asks Nora who is signed in while the app is still on its way, and beside it for what the opened page shows, so that a page waits for the slowest of
// them and not for one after the other. src/api/early.ts takes the answers in place of the app's own first questions, which have the same addresses.
// Where nobody has to be signed in nothing is asked, and no more than who it is where the device does not know who was here last.
// Before what is shown is asked for, Nora's change notices are opened, so that a change after a read is told. src/api/changes.ts goes on with them.
if (!/^\/(sign-in|approve|privacy|terms|self-service)(\/|$)/.test(location.pathname)) try {
  const who = localStorage.getItem("nora/last"), units = who ? (localStorage.getItem(`nora/${who}/units`) ?? "").split(" ").filter(Boolean) : [];
  const [, place, given] = location.pathname.split("/"), id = given && encodeURIComponent(decodeURIComponent(given));
  const threads = (more) => units.map((unit) => `/v1/graph/threads?unit=${encodeURIComponent(unit)}${more}`), few = "limit=50";
  const shown = new URLSearchParams(location.search).get("unit"), at = Math.max(0, units.indexOf(shown));
  const PLACES = `/v1/presence/places?${few}`, PEOPLE = `/v1/management/identities?${few}`, POSITIONS = "/v1/presence/positions";
  const one = (...paths) => (id ? paths : []);
  const content = {
    "": () => [...threads("").slice(at, at + 1), `/v1/graph/drafts?${few}`, PLACES],
    threads: () => one(`/v1/graph/threads/${id}`),
    circle: () => [POSITIONS, PLACES, PEOPLE],
    you: () => units.map((unit) => `/v1/graph/claims?unit=${encodeURIComponent(unit)}`),
    rooms: () => one(`/v1/management/rooms/${id}`, `/v1/management/rooms/${id}/members?${few}`, `/v1/files/documents?room=${id}&state=active&${few}`),
    people: () => one(`/v1/management/identities/${id}`, ...(id === who ? [] : [`/v1/management/rooms?person=${id}`]), PEOPLE, POSITIONS, ...threads(`&${few}`)),
  }[place];
  const paths = ["/v1/management/identities?limit=1", ...(who && content ? ["/v1/management/rooms", ...content()] : [])];
  const answers = {}, came = {}, asked = { who, at: Date.now(), turn: localStorage.getItem("nora/turn"), answers, came, stream: null };
  if (who && content && !document.hidden) {
    const source = new EventSource("/v1/changes"), stream = (asked.stream = { source, opened: 0, told: [] });
    source.onopen = () => { stream.opened = Date.now(); };
    source.onmessage = (e) => { stream.told.push(e.data); };
    // One that the app does not come for is not held open.
    setTimeout(() => { if (asked.stream) source.close(); }, 20_000);
  }
  for (const path of paths) {
    const answer = fetch(path, { credentials: "same-origin", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(20_000) });
    answer.then(() => { came[path] = Date.now(); }, () => {});
    answers[path] = answer;
  }
  globalThis.noraAsked = asked;
} catch { /* the app asks by itself */ }
