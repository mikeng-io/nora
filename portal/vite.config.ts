import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import type { ProxyOptions } from "vite";
import { defineConfig } from "vitest/config";
import { installable } from "./installable.ts";

// In development the browser still talks only to its own origin: /v1 is forwarded
// to a Nora public door on this machine when NORA_API names one.
const api = process.env.NORA_API;

/** Photographs from the air, close up for Hong Kong alone. They are asked for here, so their owner never learns who looks, or from where. */
const aerial: ProxyOptions = {
  target: "https://mapapi.hkmapservice.gov.hk", changeOrigin: true,
  rewrite: (path: string) => path.replace("/basemap/aerial", "/gs/api/v1.0.0/xyz/imagery/WGS84"),
  headers: { cookie: "", referer: "", "user-agent": "tile-proxy" },
  // It answers "no content" where it has no closer photograph; as "not found" the map keeps the coarser one.
  configure: (proxy) => void proxy.on("proxyRes", (answer) => { if (answer.statusCode === 204) answer.statusCode = 404; }),
};

export default defineConfig({
  plugins: [react(), installable()],
  // The document catalogue is still read from ../app, which finds its packages here.
  resolve: { alias: { "@": fileURLToPath(new URL("../app/src", import.meta.url)) }, dedupe: ["zod", "@json-render/core", "@json-render/react", "react"] },
  server: {
    host: "127.0.0.1",
    proxy: { "/basemap/aerial": aerial, ...(api && { "/v1": { target: api, changeOrigin: false } }) },
  },
  // MapLibre is one chunk of about 1 MB, loaded only when a map is shown.
  build: { target: "es2023", sourcemap: true, chunkSizeWarningLimit: 1100 },
  test: { environment: "jsdom" },
});
