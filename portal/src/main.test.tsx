// The app as it is opened, from its real start, asking Nora as the real build does.
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const FAULTS = "/v1/system/page-faults", SLOW = { timeout: 15_000 };
let sent: { caught_by: string; page: string }[];
const breaks = () => { throw new TypeError("Theo said: dinner"); };

async function start(path: string) {
  history.replaceState(null, "", path);
  const { sampleFetch } = await import("./api/sample/fetch");
  vi.stubGlobal("fetch", async (to: string | Request, init?: RequestInit) => {
    if (to instanceof Request) return sampleFetch(to);
    if (to === FAULTS) sent.push(JSON.parse(String(init!.body)));
    return new Response(null, { status: 401 });
  });
  await import("./main");
  await vi.waitFor(() => expect(document.querySelector("[role=alert]")).not.toBeNull(), SLOW);
}

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("scrollTo", () => {});
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  for (const name of ["ResizeObserver", "IntersectionObserver"]) vi.stubGlobal(name, class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("EventSource", class { close() {} });
  Object.assign(HTMLDialogElement.prototype, { showModal() {}, close() {} });
  vi.spyOn(console, "error").mockImplementation(() => {});
  document.body.innerHTML = '<div id="root"></div>';
  sent = [];
});
afterEach(() => {
  for (const file of ["./nora/NoraPage", "./shell/Jump", "./gate/SignIn"]) vi.doUnmock(file);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

test("a page that breaks on its first drawing is told of", async () => {
  vi.doMock("./nora/NoraPage", () => ({ NoraPage: breaks }));
  await start("/nora");
  expect(sent).toMatchObject([{ caught_by: "drawing", page: "/nora" }]);
}, 40_000);

test("so is what lies around every page", async () => {
  vi.doMock("./shell/Jump", async (real) => ({ ...(await real<object>()), Jump: breaks }));
  await start("/people/person-theo");
  expect(sent).toMatchObject([{ caught_by: "drawing", page: "/people/$id" }]);
}, 40_000);

test("and a page that nobody has to sign in for", async () => {
  vi.doMock("./gate/SignIn", () => ({ SignIn: breaks }));
  await start("/sign-in");
  expect(sent).toMatchObject([{ caught_by: "drawing", page: "/sign-in" }]);
}, 40_000);
