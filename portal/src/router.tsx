import { createRootRoute, createRoute, createRouter, lazyRouteComponent, notFound, Outlet, redirect, useParams } from "@tanstack/react-router";
import { sampled } from "./api/demo";
import { CirclePage } from "./circle/CirclePage";
import { Approve } from "./gate/Approve";
import { HandOn } from "./gate/HandOn";
import { Legal } from "./gate/Legal";
import { forgetSecret } from "./gate/returned";
import { wanted } from "./gate/way";
import { readingOf } from "./documents/address";
import { choosingOf, useGallery } from "./pictures/data";
import { PAGES, priceName, VIEWS, type PanelView } from "./panel/names";
import { t } from "./i18n";
import { NoraPage } from "./nora/NoraPage";
import { PersonPage } from "./people/PersonPage";
import { RoomPage } from "./rooms/RoomPage";
import { toCircle, toDocument, toDocuments, toFile, toHealth, toMusic, toNora, toPanel, toPerson, toRoom, toThread, toThreads, toYou } from "./shell/ahead";
import { Frame } from "./shell/Frame";
import { arrive } from "./shell/arrive";
import { Broken, NoPage } from "./shell/Lost";
import { Opened } from "./shell/opening";
import { moved } from "./shell/moved";
import { onPhone } from "./shell/phone";
import { keepPlace, putBack } from "./shell/place";
import { Waiting } from "./shell/states";
import { useTab } from "./shell/tab";
import { ThreadPage } from "./threads/ThreadPage";
import { ThreadsPage } from "./threads/ThreadsPage";
import { Weave } from "./thread/Weave";

/** Drawing documents takes a good part of the code, so it comes when one is opened: before the page changes, so there is never an empty one. */
const SignIn = lazyRouteComponent(() => import("./gate/SignIn"), "SignIn");
const DocumentsPage = lazyRouteComponent(() => import("./documents/DocumentsPage"));
const PanelPage = lazyRouteComponent(() => import("./panel/PanelPage"));
/** The page behind the link that a new Nora is set up by. */
const Begin = lazyRouteComponent(() => import("./panel/Begin"));
const SettingsPage = lazyRouteComponent(() => import("./settings/SettingsPage"), "SettingsPage");
const YouPage = lazyRouteComponent(() => import("./you/YouPage"), "YouPage");
const PicturesPage = lazyRouteComponent(() => import("./pictures/PicturesPage"));
const StatusPage = lazyRouteComponent(() => import("./status/StatusPage"));
const FilePage = lazyRouteComponent(() => import("./documents/FilePage"));
const DocumentPage = lazyRouteComponent(() => import("./documents/DocumentPage"));
const GraphPage = lazyRouteComponent(() => import("./graph/GraphPage"));
const MusicPage = lazyRouteComponent(() => import("./music/MusicPage"));
const ApiPage = lazyRouteComponent(() => import("./reference/ApiPage"));

/** One ribbon of thread lies behind every page, and moves to where the next one wants it. */
const root = createRootRoute({ staticData: { called: "lost.title" }, component: function All() { useTab(); return <><Weave /><Outlet /></>; } });

/** What an address may ask for under these names, when it is written as text. The router lays what a page accepts over the address as it
    came, so a name that is refused has to be given back empty: one that is only left out stays as it was written. */
const texts = <K extends string>(...names: K[]) => (s: Record<string, unknown>) => Object.fromEntries(names.map((k) => [k, typeof s[k] === "string" ? s[k] : undefined])) as { [k in K]?: string };

/* Without signing in: sign-in, approving a client, and the fixed legal text. */
const signIn = createRoute({
  getParentRoute: () => root,
  path: "/sign-in",
  staticData: { called: "signin.go" },
  validateSearch: (s: Record<string, unknown>): { next?: string | undefined } => ({ next: wanted(s.next) }),
  component: function Door() {
    return <><Opened /><SignIn next={signIn.useSearch().next} /></>;
  },
});
/** Where the issuer sends the browser on somebody's way into an app: `login` and `consent` hand on what it asks, and any other step says that it came to nothing. */
const handOn = createRoute({
  getParentRoute: () => root,
  path: "/sign-in/issuer/$step",
  staticData: { called: "signin.go" },
  component: function Step() {
    const { step } = handOn.useParams(), search = handOn.useSearch() as Record<string, unknown>;
    return <><Opened /><HandOn key={step} step={step} search={search} /></>;
  },
});
/** What it asks for is invented, so outside the sample there is no such page. */
const approve = createRoute({ getParentRoute: () => root, path: "/approve", staticData: { called: "you.clients" }, beforeLoad: () => { if (!sampled) throw notFound(); }, component: () => <><Opened /><Approve /></> });
/** However it is left, the secret of its link does not outlast it. */
const setUp = createRoute({ getParentRoute: () => root, path: "/set-up", staticData: { called: "signin.go" }, onLeave: forgetSecret, loader: () => Begin.preload?.(), component: () => <><Opened /><Begin /></> });
const privacy = createRoute({ getParentRoute: () => root, path: "/privacy", staticData: { called: "legal.privacy" }, component: () => <><Opened /><Legal page="privacy" /></> });
const terms = createRoute({ getParentRoute: () => root, path: "/terms", staticData: { called: "legal.terms" }, component: () => <><Opened /><Legal page="terms" /></> });

/* Signed in: every place inside the frame. */
const frame = createRoute({
  getParentRoute: () => root, id: "frame", staticData: { called: "lost.title" }, component: Frame,
  /** `?talk` on any page opens the conversation with it, and says nothing else. */
  validateSearch: (s: Record<string, unknown>): { talk?: true | undefined } => ({ talk: s.talk === undefined ? undefined : true }),
});

/** Which of their groups a page shows. */
const ofUnit = texts("unit");
/** `?who` leaves only one person's threads. */
const ofThreads = texts("unit", "who");
const threads = createRoute({
  getParentRoute: () => frame,
  path: "/",
  staticData: { called: "nav.threads" },
  validateSearch: ofThreads,
  loaderDeps: ({ search: { unit } }) => ({ unit }),
  loader: ({ deps }) => toThreads(deps.unit),
  component: function Threads() {
    return <ThreadsPage {...threads.useSearch()} />;
  },
});
const thread = createRoute({
  getParentRoute: () => frame,
  path: "/threads/$id",
  staticData: { called: "nav.threads" },
  loader: ({ params }) => toThread(params.id),
  component: function Thread() {
    const { id } = thread.useParams();
    return <ThreadPage key={id} id={id} />;
  },
});
const circle = createRoute({
  getParentRoute: () => frame,
  path: "/circle",
  staticData: { called: "nav.circle" },
  loader: toCircle,
  validateSearch: texts("who", "place", "event", "at"),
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
  validateSearch: texts("row", "tell", "who", "room"),
  component: function Graph() {
    return <GraphPage search={graph.useSearch()} came={before} />;
  },
});
const person = createRoute({
  getParentRoute: () => frame,
  path: "/people/$id",
  staticData: { called: "nav.circle" },
  loader: ({ params }) => toPerson(params.id),
  component: function Person() {
    const { id } = person.useParams();
    return <PersonPage key={id} id={id} />;
  },
});
const room = createRoute({
  getParentRoute: () => frame,
  path: "/rooms/$id",
  staticData: { called: "nav.circle" },
  loader: ({ params }) => toRoom(params.id),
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
    const search = pictures.useSearch(), open = useGallery();
    if (open === undefined) return <div className="in wide"><Waiting what={t("pictures.title")} like="wall" many={8} /></div>;
    return open ? <PicturesPage search={search} /> : <NoPage />;
  },
});
const nora = createRoute({ getParentRoute: () => frame, path: "/nora", staticData: { called: "Nora" }, loader: toNora, component: NoraPage });
const music = createRoute({ getParentRoute: () => frame, path: "/music", staticData: { called: "nav.music" }, validateSearch: ofUnit, loaderDeps: ({ search: { unit } }) => ({ unit }), loader: ({ deps }) => { toMusic(deps.unit); return MusicPage.preload?.(); }, component: function Playing() { return <MusicPage unit={music.useSearch().unit} />; } });
const documents = createRoute({
  getParentRoute: () => frame,
  path: "/documents",
  staticData: { called: "nav.documents" },
  loaderDeps: ({ search: { tab, room } }) => ({ tab, room }),
  loader: ({ deps }) => { toDocuments(deps.tab, deps.room); return DocumentsPage.preload?.(); },
  validateSearch: (s: Record<string, unknown>): { tab?: "files" | "archived"; room?: string; sort?: string; page?: number; over?: string } => ({
    tab: s.tab === "files" || s.tab === "archived" ? s.tab : undefined,
    room: typeof s.room === "string" && s.room ? s.room : undefined,
    sort: typeof s.sort === "string" && s.sort ? s.sort : undefined,
    page: Number(s.page) > 1 ? Number(s.page) : undefined,
    over: typeof s.over === "string" && s.over ? s.over : undefined,
  }),
  component: function Documents() {
    const { tab = "documents", room } = documents.useSearch();
    return <DocumentsPage tab={tab} room={room} />;
  },
});
/** One file: made by Nora or sent in a room. Old `/artifacts/$id` links lead here through `moved.ts`. */
const file = createRoute({
  getParentRoute: () => frame,
  path: "/files/$id",
  staticData: { called: "files.tab" },
  loader: ({ params }) => { toFile(params.id); return FilePage.preload?.(); },
  component: function File() {
    const { id } = file.useParams();
    return <FilePage key={id} id={id} />;
  },
});
const document_ = createRoute({
  getParentRoute: () => frame,
  path: "/documents/$id",
  staticData: { called: "nav.documents" },
  loader: ({ params }) => { toDocument(params.id); return DocumentPage.preload?.(); },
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
  loader: () => { toYou(); return YouPage.preload?.(); },
  validateSearch: (s: Record<string, unknown>): { view?: "control" | undefined } => ({ view: s.view === "control" ? s.view : undefined }),
  component: function You() {
    const go = you.useNavigate();
    // Without the page's own transition, which would hold the glass still while it slides.
    return <YouPage view={you.useSearch().view ?? "beliefs"} show={(view) => void go({ search: view === "control" ? { view } : {}, replace: true, viewTransition: false })} />;
  },
});
const settings = createRoute({ getParentRoute: () => frame, path: "/settings", staticData: { called: "nav.settings" }, loader: () => SettingsPage.preload?.(), component: () => <SettingsPage /> });
const reference = createRoute({ getParentRoute: () => frame, path: "/api", staticData: { called: "api.title" }, component: () => <ApiPage /> });
/** The control panel: its first page, and each other one below that. */
const ofPanel = { getParentRoute: () => frame, staticData: { called: "nav.panel" }, loader: () => { toPanel(); return PanelPage.preload?.(); } } as const;
/** What of a page is shown stands in its address as words, whatever they look like. */
const viewed = { validateSearch: (s: Record<string, unknown>): PanelView => Object.fromEntries(VIEWS.map((k) => [k, s[k] === undefined || s[k] === "" || typeof s[k] === "object" ? undefined : k === "page" ? Number(s[k]) || undefined : String(s[k])])) } as const;
const panel = createRoute({ ...ofPanel, ...viewed, path: "/panel", component: () => <PanelPage page="overview" /> });
// A price has an address of its own, and is a page of Usage.
const PageOfPanel = ({ page, item }: { page: string; item?: string }) => { const at = page === "prices" ? "usage" : page; return <PanelPage key={at} page={PAGES.find((p) => p === at && p !== "overview")} item={item} />; };
/** One component for a page and for one thing of it, so that the page stays as it was where the thing opens in it, as a person does on the board. */
function OfPanel() {
  const { page, item } = useParams({ strict: false }) as { page: string; item?: string };
  return <PageOfPanel page={page} {...(item !== undefined && { item })} />;
}
/** An address that a page of the panel had before leads on. */
const movedOn = ({ location }: { location: { href: string } }) => {
  const href = moved(location.href);
  if (href) throw redirect({ href, replace: true });
};
const panelPage = createRoute({ ...ofPanel, ...viewed, path: "/panel/$page", beforeLoad: (to) => { movedOn(to); /* The prices stand on Usage, and have no page of their own. */ if (to.params.page === "prices") throw redirect({ to: "/panel/$page", params: { page: "usage" }, search: to.search, replace: true }); }, component: OfPanel });
/** One thing of a page, such as a connection or something she did. */
const panelItem = createRoute({ ...ofPanel, ...viewed, path: "/panel/$page/$item", /* Where a price was before, by the model's own name. */ beforeLoad: (to) => { movedOn(to); const { params } = to; if (params.page === "usage") throw redirect({ to: "/panel/$page/$item", params: { page: "prices", item: priceName(params.item!) }, search: to.search, replace: true }); }, component: OfPanel });
/** On a phone the days before of one part open over the page, which its address says (./panel/over.ts). */
const health = createRoute({ getParentRoute: () => frame, path: "/health", validateSearch: (s: Record<string, unknown>): { over?: string | undefined } => ({ over: typeof s.over === "string" && s.over ? s.over : undefined }), staticData: { called: "nav.health" }, loader: () => { toHealth(); return StatusPage.preload?.(); }, component: () => <StatusPage /> });

/** Every other address: where an old one leads now, and else that there is no such page, inside the frame like any other. */
const other = createRoute({
  getParentRoute: () => frame,
  path: "$",
  staticData: { called: "lost.title" },
  beforeLoad: movedOn,
  component: NoPage,
});

const routeTree = root.addChildren([
  signIn, handOn, approve, setUp, privacy, terms,
  frame.addChildren([threads, thread, circle, graph, person, room, pictures, nora, music, documents, document_, file, you, settings, reference, panel, panelPage, panelItem, health, other]),
]);

export const router = createRouter({
  routeTree,
  // A hand that rests on the way to a page, or a finger that touches it, has the page's code and what it reads asked for.
  defaultPreload: "intent",
  defaultPreloadDelay: 80,
  // Whether what was read is still true is the cache's to say (src/api/cache.ts).
  defaultPreloadStaleTime: 0,
  // A step that stays on the page, as opening the conversation over it is, is no change of pages.
  defaultViewTransition: { types: ({ hrefChanged }) => (hrefChanged ? [] : false) },
  defaultNotFoundComponent: () => <main><NoPage /></main>,
  defaultErrorComponent: Broken,
});

// Each page reopens where it was left. The router's own way of doing this also moves the
// conversation and the menu, which stay on screen from page to page.
const left = new Map<string, number>();
/** An older version of a document is another page to read, with a place of its own, and so are the pictures of one person, the papers of one room and each page of a table. */
const pageOf = ({ pathname, search }: { pathname: string; search: { version?: number; person?: string; room?: string; page?: number } }) => `${pathname} ${search.version ?? ""} ${pathname === "/pictures" ? search.person ?? "" : ""} ${pathname === "/documents" ? search.room ?? "" : ""} ${search.page ?? ""}`;
/** Where on it a page was left, in px. */
export const placeOf = (page: { pathname: string; search: object }) => left.get(pageOf(page)) ?? 0;
/** The board of people, and on it one of them opened. */
const BOARD = /^\/panel\/people(\/[^/]+)?$/;
history.scrollRestoration = "manual";
let turned = false, leafed = false;
router.history.subscribe(({ action }) => { turned = action.type === "PUSH"; });
router.subscribe("onBeforeLoad", ({ fromLocation, toLocation }) => {
  if (!fromLocation) return;
  left.set(pageOf(fromLocation), scrollY);
  // Turned to by its button a page of a table is read from the top of that table, and by the browser's way back from where it was left.
  leafed = turned && fromLocation.pathname === toLocation.pathname && (fromLocation.search as { page?: number }).page !== (toLocation.search as { page?: number }).page;
  if (leafed) left.delete(pageOf(toLocation));
  if (toLocation.pathname === "/graph" && fromLocation.pathname !== "/graph") before = fromLocation.pathname;
  if (fromLocation.pathname !== "/pictures" || toLocation.pathname !== "/pictures") return;
  // Whoever narrows the wall under their eyes stays where they are; a name on an opened picture leads to the top of another wall.
  const [from, to] = [fromLocation.search, toLocation.search] as { person?: string; open?: string }[];
  if (!from!.open && !to!.open) left.set(pageOf(toLocation), scrollY);
  else if (from!.open && !to!.open && from!.person !== to!.person) left.delete(pageOf(toLocation));
});
/** Whether somebody went somewhere. A page that only puts its own address right takes no focus from what they are at. */
let went = false;
router.history.subscribe(({ action }) => { went ||= action.type !== "REPLACE"; });
router.subscribe("onRendered", ({ fromLocation, toLocation }) => {
  const own = !went && document.activeElement !== document.body;
  went = false;
  if (!fromLocation) return putBack();
  // There a person opens in their own row: the address is theirs, and the page stays where it was.
  if (!onPhone.get() && BOARD.test(fromLocation.pathname) && BOARD.test(toLocation.pathname)) return;
  const table = leafed ? document.querySelector("[data-in-address]") : null;
  if (table) table.scrollIntoView({ block: "start" }); else scrollTo(0, placeOf(toLocation));
  // Where it was left before the app was loaded anew, only the browser's step still knows.
  if (!left.has(pageOf(toLocation))) putBack();
  if (toLocation.pathname !== fromLocation.pathname && !own) arrive();
});
keepPlace();

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
  interface HistoryState {
    from?: { path: string; view: Record<string, string | number | undefined> };
    over?: boolean;
    ended?: boolean;
  }
}
