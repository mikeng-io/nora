import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import type { Plugin } from "vite";

const ICONS = "../app/public/icons";
const manifest = {
  id: "/",
  name: "Nora",
  short_name: "Nora",
  description: "What Nora keeps track of for the groups you share.",
  start_url: "/",
  scope: "/",
  display: "standalone",
  background_color: "#F4F1EA",
  theme_color: "#F4F1EA",
  icons: [
    { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
    { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
    { src: "/icons/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
  ],
};

/** Makes the built portal an app a person can install: its manifest, its icons and its worker. */
export function installable(): Plugin {
  return {
    name: "installable",
    apply: "build",
    enforce: "post",
    transformIndexHtml: () => [
      { tag: "link", attrs: { rel: "manifest", href: "/manifest.webmanifest" }, injectTo: "head" },
      { tag: "link", attrs: { rel: "apple-touch-icon", href: "/icons/apple-touch-icon.png" }, injectTo: "head" },
      // What a chat shows of a link to any page: that it is the portal, and nothing of what is behind it.
      { tag: "meta", attrs: { name: "description", content: manifest.description }, injectTo: "head" },
      ...Object.entries({ type: "website", site_name: manifest.name, title: manifest.name, description: manifest.description })
        .map(([what, content]) => ({ tag: "meta", attrs: { property: `og:${what}`, content }, injectTo: "head" as const })),
    ],
    generateBundle(_, bundle) {
      const emit = (fileName: string, source: string | Uint8Array) => this.emitFile({ type: "asset", fileName, source });
      for (const { src } of manifest.icons) emit(src.slice(1), readFileSync(`${ICONS}/${src.split("/").at(-1)}`));
      emit("icons/apple-touch-icon.png", readFileSync(`${ICONS}/apple-touch-icon.png`));
      emit("manifest.webmanifest", JSON.stringify(manifest));
      // The code and the Latin letters are kept at once; diagrams and other scripts' letters when they are first used.
      const ours = new Set<string>();
      const reach = (name: string) => {
        const file = bundle[name];
        if (ours.has(name) || file?.type !== "chunk" || file.moduleIds.some((m) => m.includes("/node_modules/mermaid/"))) return;
        ours.add(name);
        [...file.imports, ...file.dynamicImports].forEach(reach);
      };
      for (const file of Object.values(bundle)) if (file.type === "chunk" && file.isEntry) reach(file.fileName);
      const files = Object.values(bundle).filter((f) => (f.type === "chunk" ? ours.has(f.fileName) : /\.(m?js|css|svg)$|-latin-wght-/.test(f.fileName)))
        .map((f) => `/${f.fileName}`).sort();
      const version = createHash("sha256").update(files.join()).digest("hex").slice(0, 12);
      emit("worker.js", `const APP = ${JSON.stringify({ version, files })};\n${readFileSync("worker.js", "utf8")}`);
    },
  };
}
