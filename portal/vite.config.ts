import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { installable } from "./installable.ts";

// In development the browser still talks only to its own origin: /v1 is forwarded
// to a Nora public door on this machine when NORA_API names one.
const api = process.env.NORA_API;
const version = JSON.parse(readFileSync(new URL("../.release-please-manifest.json", import.meta.url), "utf8"))["."];

export default defineConfig({
  plugins: [react(), installable()],
  define: { __RELEASE__: JSON.stringify(version) },
  // The document catalogue is still read from ../app, which finds its packages here.
  resolve: { alias: { "@": fileURLToPath(new URL("../app/src", import.meta.url)) }, dedupe: ["zod", "@json-render/core", "@json-render/react", "react"] },
  server: {
    host: "127.0.0.1",
    proxy: api ? { "/v1": { target: api, changeOrigin: false } } : undefined,
  },
  // MapLibre is one chunk of about 1 MB, loaded only when a map is shown.
  build: { target: "es2023", sourcemap: true, chunkSizeWarningLimit: 1100 },
  test: { environment: "jsdom", setupFiles: ["./src/testClock.ts"] },
});
