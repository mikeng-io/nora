import "@fontsource-variable/bricolage-grotesque";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "@fontsource-variable/noto-sans-hk";
import "./styles.css";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { SignedOut, Unavailable } from "./api/client";
import { router } from "./router";

// What Nora holds is never kept once the page is gone, and an old answer is shown only
// while a new one is asked for.
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      // Nora saying that she cannot is an answer; only silence is asked again.
      retry: (count, error) => !(error instanceof SignedOut) && !(error instanceof Unavailable && error.when) && count < 2,
    },
  },
});

if (import.meta.env.PROD) void navigator.serviceWorker?.register("/worker.js");

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
