import { createRootRoute, createRoute, createRouter, lazyRouteComponent, Outlet } from "@tanstack/react-router";
import { CirclePage, type CircleSearch } from "./circle/CirclePage";
import { Approve } from "./gate/Approve";
import { Legal } from "./gate/Legal";
import { SignIn } from "./gate/SignIn";
import { readingOf } from "./documents/address";
import { choosingOf } from "./pictures/data";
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
const PicturesPage = lazyRouteComponent(() => import("./pictures/PicturesPage"));
const StatusPage = lazyRouteComponent(() => import("./status/StatusPage"));
const DocumentPage = lazyRouteComponent(() => import("./documents/DocumentPage"));
const GraphPage = lazyRouteComponent(() => import("./graph/GraphPage"));
const MusicPage = lazyRouteComponent(() => import("./music/MusicPage"));

/** One ribbon of thread lies behind every page, and moves to where the next one wants it. */
const root = createRootRoute({ staticData: { called: "lost.title" }, component: function All() { useTab(); return <><Weave /><Outlet /></>; } });

/* Without signing in: sign-in, approving a client, and the fixed legal text. */
const signIn = createRoute({ getParentRoute: () => root, path: "/sign-in", staticData: { called: "signin.go" }, component: SignIn });
const approve = createRoute({ getParentRoute: () => root, path: "/approve", staticData: { called: "you.clients" }, component: Approve });
const privacy = createRoute({ getParentRoute: () => root, path: "/privacy", staticData: { called: "legal.privacy" }, component: () => <Legal page="privacy" /> });
const terms = createRoute({ getParentRoute: () => root, path: "/terms", staticData: { called: "legal.terms" }, component: () => <Legal page="terms" /> });

/* Signed in: every place inside the frame. */
const frame = createRoute({ getParentRoute: () => root, id: "frame", staticData: { called: "lost.title" }, component: Frame });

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
const pictures = createRoute({
  getParentRoute: () => frame,
  path: "/pictures",
  staticData: { called: "pictures.title" },
  loader: () => PicturesPage.preload?.(),
  validateSearch: choosingOf,
  component: function Pictures() {
    return <PicturesPage search={pictures.useSearch()} />;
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
const you = createRoute({ getParentRoute: () => frame, path: "/you", staticData: { called: "nav.you" }, component: YouPage });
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
  frame.addChildren([threads, thread, circle, graph, person, room, pictures, nora, music, documents, document_, you, settings, manage, status]),
]);

export const router = createRouter({
  routeTree,
  defaultViewTransition: true,
  defaultNotFoundComponent: NoPage,
  defaultErrorComponent: Broken,
});

// Each page reopens where it was left. The router's own way of doing this also moves the
// conversation and the menu, which stay on screen from page to page.
const left = new Map<string, number>();
/** An older version of a document is another page to read, with a place of its own, and so are the pictures of one person. */
const pageOf = ({ pathname, search }: { pathname: string; search: { version?: number; person?: string } }) => `${pathname} ${search.version ?? ""} ${pathname === "/pictures" ? search.person ?? "" : ""}`;
history.scrollRestoration = "manual";
router.subscribe("onBeforeLoad", ({ fromLocation, toLocation }) => {
  if (!fromLocation) return;
  left.set(pageOf(fromLocation), scrollY);
  if (toLocation.pathname === "/graph" && fromLocation.pathname !== "/graph") before = fromLocation.pathname;
  if (fromLocation.pathname !== "/pictures" || toLocation.pathname !== "/pictures") return;
  // Whoever narrows the wall under their eyes stays where they are; a name on an opened picture leads to the top of another wall.
  const [from, to] = [fromLocation.search, toLocation.search] as { person?: string; open?: string }[];
  if (!from!.open && !to!.open) left.set(pageOf(toLocation), scrollY);
  else if (from!.open && !to!.open && from!.person !== to!.person) left.delete(pageOf(toLocation));
});
router.subscribe("onRendered", ({ toLocation }) => scrollTo(0, left.get(pageOf(toLocation)) ?? 0));

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
