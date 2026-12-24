import "./start";
import "@fontsource-variable/bricolage-grotesque";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "@fontsource-variable/noto-sans-hk";
import "@fontsource-variable/noto-sans-sc";
import "./styles.css";
import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { newCache } from "./api/cache";
import { watched } from "./reports";
import { router } from "./router";
import { timed } from "./visits";

// Only who is signed in is read here; each person's own reads have a cache of their own.
const queryClient = newCache();

if (import.meta.env.PROD) void navigator.serviceWorker?.register("/worker.js").then((worker) => {
  // An app that stays open for days asks for a newer one whenever it is looked at again.
  document.addEventListener("visibilitychange", () => { if (!document.hidden) worker.update().catch(() => {}); });
}, () => {});

timed(router);
createRoot(document.getElementById("root")!, watched(router)).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
