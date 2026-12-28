import { afterAll, beforeAll, expect, test, vi } from "vitest";
import { build, type Rolldown } from "vite";

/** Everything that a build of these files is made of, by the file it ends up in. */
async function builtOf(...input: string[]) {
  const { output } = (await build({ root: `${import.meta.dirname}/../..`, logLevel: "silent", build: { write: false, minify: false, sourcemap: false, rolldownOptions: { input, preserveEntrySignatures: "strict" } } })) as Rolldown.RolldownOutput;
  return output.flatMap((file) => (file.type === "chunk" ? file.moduleIds.map((id) => id.split("/src/")[1] ?? "") : []));
}
beforeAll(() => void vi.stubEnv("NODE_ENV", "production"));
afterAll(() => void vi.unstubAllEnvs());

test.each([["api", false], ["", true]] as const)("a build with VITE_NORA_DATA=%s has files of the sample beside the panel and a call: %s", async (data, there) => {
  vi.stubEnv("VITE_NORA_DATA", data);
  const files = await builtOf("src/api/panel.ts", "src/call/line.ts");
  expect(files).toEqual(expect.arrayContaining(["api/panel.ts", "call/line.ts"]));
  expect(["api/sample/panel.ts", "api/sample/settings.ts", "call/sample.ts"].map((file) => files.includes(file))).toEqual([there, there, there]);
});
