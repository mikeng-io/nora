import { defineConfig } from "vitest/config";

// The checks that need a real browser and a build of the sample: `npm run check:browser`.
export default defineConfig({ test: { include: ["src/conventions.browser.ts"], environment: "node", testTimeout: 20_000 } });
