import { createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { Frame, NotBuilt } from "./shell/Frame";
import { ThreadPage } from "./threads/ThreadPage";
import { ThreadsPage } from "./threads/ThreadsPage";

const root = createRootRoute({ component: Frame });

const threads = createRoute({
  getParentRoute: () => root,
  path: "/",
  validateSearch: (search: Record<string, unknown>): { unit?: string } =>
    typeof search.unit === "string" ? { unit: search.unit } : {},
  component: function Threads() {
    const { unit } = threads.useSearch();
    return <ThreadsPage unit={unit} />;
  },
});

const thread = createRoute({
  getParentRoute: () => root,
  path: "/threads/$id",
  component: function Thread() {
    const { id } = thread.useParams();
    return <ThreadPage key={id} id={id} />;
  },
});

const circle = createRoute({ getParentRoute: () => root, path: "/circle", component: () => <NotBuilt title="Circle" /> });
const you = createRoute({ getParentRoute: () => root, path: "/you", component: () => <NotBuilt title="You" /> });
const manage = createRoute({ getParentRoute: () => root, path: "/manage", component: () => <NotBuilt title="Manage" /> });

const routeTree = root.addChildren([
  threads,
  thread,
  circle,
  you,
  manage,
]);

export const router = createRouter({
  routeTree,
  defaultViewTransition: true,
  scrollRestoration: true,
  getScrollRestorationKey: (location) => location.pathname,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
