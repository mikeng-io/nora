import "./start";
import "@fontsource-variable/bricolage-grotesque";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./styles.css";
import "./ui/ui.css";
import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { newCache } from "./api/cache";
import { language, learn } from "./i18n";
import { watched } from "./reports";
import { placeOf, router } from "./router";
import { takeNewer } from "./shell/newer";
import { timed } from "./visits";

// Only who is signed in is read here; each person's own reads have a cache of their own.
const queryClient = newCache();

if (import.meta.env.PROD) void navigator.serviceWorker?.register("/worker.js").then((worker) => takeNewer(router, worker, placeOf), () => {});

// The Chinese letters are named in two hundred pieces, more than all of the app's own style, so the first page does not wait for that list. Until it is there the device's own letters stand.
void import("./letters");

timed(router);
// Nothing is drawn before the words of the reader's own language are here, or it would stand in English for a moment.
void learn(language.get()).then(() => createRoot(document.getElementById("root")!, watched(router)).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
));
