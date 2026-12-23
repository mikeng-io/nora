import { createRootRoute, createRoute, createRouter, lazyRouteComponent, notFound, Outlet } from "@tanstack/react-router";
import { sampled } from "./api/demo";
import { CirclePage, type CircleSearch } from "./circle/CirclePage";
import { Approve } from "./gate/Approve";
import { Legal } from "./gate/Legal";
import { SignIn } from "./gate/SignIn";
import { readingOf } from "./documents/address";
import { VIEWS, type View } from "./manage/views";
import { NoraPage } from "./nora/NoraPage";
import { PersonPage } from "./people/PersonPage";
import { RoomPage } from "./rooms/RoomPage";
import { SettingsPage } from "./settings/SettingsPage";
import { Frame } from "./shell/Frame";
import { Broken, NoPage } from "./shell/Lost";
import { useTab } from "./shell/tab";
import { ThreadPage } from "./threads/ThreadPage";
import { ThreadsPage } from "./threads/ThreadsPage";
import { Weave } from "./thread/Weave";
import { YouPage } from "./you/YouPage";

/** Drawing documents takes a good part of the code, so it comes when one is opened: before the page changes, so there is never an empty one. */
const DocumentsPage = lazyRouteComponent(() => import("./documents/DocumentsPage"));
const ManagePage = lazyRouteComponent(() => import("./manage/ManagePage"), "ManagePage");
const StatusPage = lazyRouteComponent(() => import("./status/StatusPage"));
const DocumentPage = lazyRouteComponent(() => import("./documents/DocumentPage"));
const GraphPage = lazyRouteComponent(() => import("./graph/GraphPage"));
const MusicPage = lazyRouteComponent(() => import("./music/MusicPage"));

/** One ribbon of thread lies behind every page, and moves to where the next one wants it. */
const root = createRootRoute({ staticData: { called: "lost.title" }, component: function All() { useTab(); return <><Weave /><Outlet /></>; } });

/* Without signing in: sign-in, approving a client, and the fixed legal text. */
const signIn = createRoute({ getParentRoute: () => root, path: "/sign-in", staticData: { called: "signin.go" }, component: SignIn });
/** What it asks for is invented, so outside the sample there is no such page. */
const approve = createRoute({ getParentRoute: () => root, path: "/approve", staticData: { called: "you.clients" }, beforeLoad: () => { if (!sampled) throw notFound(); }, component: Approve });
const privacy = createRoute({ getParentRoute: () => root, path: "/privacy", staticData: { called: "legal.privacy" }, component: () => <Legal page="privacy" /> });
const terms = createRoute({ getParentRoute: () => root, path: "/terms", staticData: { called: "legal.terms" }, component: () => <Legal page="terms" /> });

/* Signed in: every place inside the frame. */
const frame = createRoute({
  getParentRoute: () => root, id: "frame", staticData: { called: "lost.title" }, component: Frame,
  /** `?talk` on any page opens the conversation with it, and says nothing else. */
  validateSearch: (s: Record<string, unknown>): { talk?: true } => ("talk" in s ? { talk: true } : {}),
});

/** Which of their groups a page shows. */
const ofUnit = (s: Record<string, unknown>): { unit?: string } => (typeof s.unit === "string" ? { unit: s.unit } : {});
const threads = createRoute({
  getParentRoute: () => frame,
  path: "/",
  staticData: { called: "nav.threads" },
  validateSearch: ofUnit,
  component: function Threads() {
    return <ThreadsPage unit={threads.useSearch().unit} />;
  },
});
const thread = createRoute({
  getParentRoute: () => frame,
  path: "/threads/$id",
  staticData: { called: "nav.threads" },
  component: function Thread() {
    const { id } = thread.useParams();
    return <ThreadPage key={id} id={id} />;
  },
});
const circle = createRoute({
  getParentRoute: () => frame,
  path: "/circle",
  staticData: { called: "nav.circle" },
  validateSearch: (s: Record<string, unknown>): CircleSearch =>
    Object.fromEntries((["who", "place", "event", "at"] as const).flatMap((k) => (typeof s[k] === "string" ? [[k, s[k]]] : []))),
  component: function Circle() {
    return <CirclePage search={circle.useSearch()} />;
  },
});
/** The page the graph was opened from: its ribbon of thread is what the graph unwinds from. */
let before = "/";
const graph = createRoute({
  getParentRoute: () => frame,
  path: "/graph",
  staticData: { called: "nav.graph" },
  loader: () => GraphPage.preload?.(),
  validateSearch: (s: Record<string, unknown>): { row?: string; tell?: string } =>
    Object.fromEntries((["row", "tell"] as const).flatMap((k) => (typeof s[k] === "string" ? [[k, s[k]]] : []))),
  component: function Graph() {
    return <GraphPage search={graph.useSearch()} came={before} />;
  },
});
const person = createRoute({
  getParentRoute: () => frame,
  path: "/people/$id",
  staticData: { called: "nav.circle" },
  component: function Person() {
    const { id } = person.useParams();
    return <PersonPage key={id} id={id} />;
  },
});
const room = createRoute({
  getParentRoute: () => frame,
  path: "/rooms/$id",
  staticData: { called: "nav.circle" },
  component: function Room() {
    const { id } = room.useParams();
    return <RoomPage key={id} id={id} />;
  },
});
const nora = createRoute({ getParentRoute: () => frame, path: "/nora", staticData: { called: "Nora" }, component: NoraPage });
const music = createRoute({ getParentRoute: () => frame, path: "/music", staticData: { called: "nav.music" }, validateSearch: ofUnit, loader: () => MusicPage.preload?.(), component: function Playing() { return <MusicPage unit={music.useSearch().unit} />; } });
const documents = createRoute({
  getParentRoute: () => frame,
  path: "/documents",
  staticData: { called: "nav.documents" },
  loader: () => DocumentsPage.preload?.(),
  validateSearch: (s: Record<string, unknown>): { tab?: "files" } => (s.tab === "files" ? { tab: "files" } : {}),
  component: function Documents() {
    return <DocumentsPage tab={documents.useSearch().tab ?? "documents"} />;
  },
});
const document_ = createRoute({
  getParentRoute: () => frame,
  path: "/documents/$id",
  staticData: { called: "nav.documents" },
  loader: () => DocumentPage.preload?.(),
  validateSearch: readingOf,
  component: function Document() {
    const { id } = document_.useParams();
    const { version, slide } = document_.useSearch();
    return <DocumentPage key={id} id={id} version={version} slide={slide} />;
  },
});
const you = createRoute({
  getParentRoute: () => frame,
  path: "/you",
  staticData: { called: "nav.you" },
  validateSearch: (s: Record<string, unknown>): { view?: "control" } => (s.view === "control" ? { view: "control" } : {}),
  component: function You() {
    const go = you.useNavigate();
    // What the address asks for reaches the page also when there is no such side.
    const side = you.useSearch().view === "control" ? "control" : "beliefs";
    // Without the page's own transition, which would hold the glass still while it slides.
    return <YouPage view={side} show={(view) => void go({ search: view === "control" ? { view } : {}, replace: true, viewTransition: false })} />;
  },
});
const settings = createRoute({ getParentRoute: () => frame, path: "/settings", staticData: { called: "nav.settings" }, component: SettingsPage });
const manage = createRoute({
  getParentRoute: () => frame,
  path: "/manage",
  staticData: { called: "nav.manage" },
  loader: () => ManagePage.preload?.(),
  validateSearch: (s: Record<string, unknown>): { view?: View } => { const view = VIEWS.find((v) => v === s.view && v !== "people"); return view ? { view } : {}; },
  component: function Manage() {
    return <ManagePage view={manage.useSearch().view ?? "people"} />;
  },
});
const status = createRoute({ getParentRoute: () => frame, path: "/status", staticData: { called: "nav.status" }, loader: () => StatusPage.preload?.(), component: () => <StatusPage /> });

const routeTree = root.addChildren([
  signIn, approve, privacy, terms,
  frame.addChildren([threads, thread, circle, graph, person, room, nora, music, documents, document_, you, settings, manage, status]),
]);

export const router = createRouter({
  routeTree,
  // A step that stays on the page, as opening the conversation over it is, is no change of pages.
  defaultViewTransition: { types: ({ hrefChanged }) => (hrefChanged ? [] : false) },
  defaultNotFoundComponent: NoPage,
  defaultErrorComponent: Broken,
});

// Each page reopens where it was left. The router's own way of doing this also moves the
// conversation and the menu, which stay on screen from page to page.
const left = new Map<string, number>();
/** An older version of a document is another page to read, with a place of its own. */
const pageOf = ({ pathname, search }: { pathname: string; search: object }) => `${pathname} ${(search as { version?: number }).version ?? ""}`;
history.scrollRestoration = "manual";
router.subscribe("onBeforeLoad", ({ fromLocation, toLocation }) => {
  if (!fromLocation) return;
  left.set(pageOf(fromLocation), scrollY);
  if (toLocation.pathname === "/graph" && fromLocation.pathname !== "/graph") before = fromLocation.pathname;
});
router.subscribe("onRendered", ({ toLocation }) => scrollTo(0, left.get(pageOf(toLocation)) ?? 0));

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
