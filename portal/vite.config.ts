import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// In development the browser still talks only to its own origin: /v1 is forwarded
// to a Nora public door on this machine when NORA_API names one.
const api = process.env.NORA_API;

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    proxy: api ? { "/v1": { target: api, changeOrigin: false } } : undefined,
  },
  build: { target: "es2023", sourcemap: true },
  test: { environment: "jsdom" },
});
