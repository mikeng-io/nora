import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { installable } from "./installable";

// In development the browser still talks only to its own origin: /v1 is forwarded
// to a Nora public door on this machine when NORA_API names one.
const api = process.env.NORA_API;

export default defineConfig({
  plugins: [react(), installable()],
  server: {
    host: "127.0.0.1",
    proxy: api ? { "/v1": { target: api, changeOrigin: false } } : undefined,
  },
  // MapLibre is one chunk of about 1 MB, loaded only when a map is shown.
  build: { target: "es2023", sourcemap: true, chunkSizeWarningLimit: 1100 },
  test: { environment: "jsdom" },
});
