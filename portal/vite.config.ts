import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { installable } from "./installable.ts";

// In development the browser still talks only to its own origin: /v1 is forwarded
// to a Nora public door on this machine when NORA_API names one.
const api = process.env.NORA_API;
const version = JSON.parse(readFileSync(new URL("../.release-please-manifest.json", import.meta.url), "utf8"))["."];
// Which map scripts/basemap.sh fetched and how far it reaches. Tests and a checkout without one have none.
const area = new URL("public/basemap/area.json", import.meta.url);
const map = !process.env.VITEST && existsSync(area) ? JSON.parse(readFileSync(area, "utf8")) : null;

export default defineConfig({
  plugins: [react(), tailwindcss(), installable(map?.at)],
  define: { __RELEASE__: JSON.stringify(version), __MAP__: JSON.stringify(map) },
  resolve: { alias: { "@portal": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    host: "127.0.0.1",
    proxy: api ? { "/v1": { target: api, changeOrigin: false, ws: true } } : undefined,
  },
  // MapLibre is one chunk of about 1 MB, loaded only when a map is shown.
  build: {
    target: "es2023", sourcemap: true, chunkSizeWarningLimit: 1100,
    // Cloudflare keeps a script by its ending, and .mjs is none that it knows.
    rolldownOptions: {
      output: { assetFileNames: ({ names }) => `assets/[name]-[hash]${names[0]?.endsWith(".mjs") ? ".js" : "[extname]"}` },
      // A build that asks Nora has no use for the sample, and everybody's first load would carry what its files make as they load.
      ...(process.env.VITE_NORA_DATA === "api" && { treeshake: { moduleSideEffects: [{ test: /\/api\/sample\/|sampleCity/, sideEffects: false }] } }),
    },
  },
  // Longer than a wait inside a test, or a machine that stands still ends a test that still waits.
  test: { environment: "jsdom", setupFiles: ["./src/testClock.ts", "./src/testWaits.ts"], testTimeout: 120_000, hookTimeout: 120_000 },
});
