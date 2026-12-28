import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import type { Plugin, Rolldown } from "vite";
import { PAGES as PANEL } from "./src/panel/names.ts";

const ICONS = "icons";
const manifest = {
  // By this a browser knows the app somebody installed before this portal stood here, and brings it up to date instead of keeping two.
  id: "/today",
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

const named = (text: string) => createHash("sha256").update(text).digest("hex").slice(0, 12);
/** The pages that are files of their own and open at one address. The map's have more to ask for: mapper.js. */
export const PAGES = { "/graph": "graph/GraphPage", "/documents": "documents/DocumentsPage", "/music": "music/MusicPage", "/health": "status/StatusPage", "/settings": "settings/SettingsPage", "/you": "you/YouPage", "/sign-in": "gate/SignIn", ...Object.fromEntries(PANEL.map((page) => [page === "overview" ? "/panel" : `/panel/${page}`, "panel/PanelPage"])) };
/** What runs before anything else, a file of its own, for the content policy lets no script stand in the page. `at` names the map that this build was made with. */
function first(bundle: Rolldown.OutputBundle, at?: string) {
  const ours = ["theme.js", "opening.js", "asker.js"].map((name) => readFileSync(name, "utf8")), all = Object.values(bundle);
  const chunks = all.filter((f) => f.type === "chunk"), draws = chunks.find((c) => c.moduleIds.some((m) => m.endsWith("/src/map/city.ts")));
  const begun = new Set(chunks.filter((c) => c.isEntry).flatMap((c) => [c.fileName, ...c.imports])), missing = (c: Rolldown.OutputChunk) => [c.fileName, ...c.imports].filter((name) => !begun.has(name));
  const pages = Object.entries(PAGES).flatMap(([at, page]) => chunks.filter((c) => c.facadeModuleId?.endsWith(`/src/${page}.tsx`)).map((c) => [at, missing(c).map((name) => `/${name}`)]));
  ours.push(`{ const PAGES = ${JSON.stringify(Object.fromEntries(pages))};\n${readFileSync("pager.js", "utf8")}}\n`);
  const worker = all.find((f) => f.type === "asset" && f.names.some((name) => name.startsWith("maplibre-gl-worker")));
  if (at && draws && worker) {
    const needs = missing(draws);
    const code = needs.map((name) => ["modulepreload", "script", `/${name}`]);
    for (const c of chunks) if (needs.includes(c.fileName)) for (const css of c.viteMetadata?.importedCss ?? []) code.push(["preload", "style", `/${css}`]);
    ours.push(`{ const MAP = ${JSON.stringify({ code, worker: `/${worker.fileName}`, city: `/basemap/${at}/city.bin` })};\n${readFileSync("mapper.js", "utf8")}}\n`);
  }
  const source = ours.join("");
  return { source, fileName: `assets/first-${named(source)}.js` };
}
/** The headers the page is sent with are kept with it, so other headers make another version. */
const SERVED = readFileSync("../deploy/portal/Caddyfile", "utf8");

/** What few open and is large: kept on a device only once it was used there. */
const RARE = /\/node_modules\/(mermaid|swagger-ui-dist|recharts)\//;

/** Makes the built portal an app a person can install: its manifest, its icons and its worker. */
export function installable(map?: string): Plugin {
  return {
    name: "installable",
    apply: "build",
    enforce: "post",
    // The first script stands before the style, which it would else wait for, and like every file until then says nothing of the page's address.
    transformIndexHtml: (_, { bundle }) => [
      { tag: "script", attrs: { src: `/${first(bundle ?? {}, map).fileName}`, referrerpolicy: "no-referrer" }, injectTo: "head-prepend" },
      { tag: "link", attrs: { rel: "manifest", href: "/manifest.webmanifest" }, injectTo: "head" },
      { tag: "link", attrs: { rel: "apple-touch-icon", href: "/icons/apple-touch-icon.png" }, injectTo: "head" },
      // What a chat shows of a link to any page: that it is the portal, and nothing of what is behind it.
      { tag: "meta", attrs: { name: "description", content: manifest.description }, injectTo: "head" },
      ...Object.entries({ type: "website", site_name: manifest.name, title: manifest.name, description: manifest.description })
        .map(([what, content]) => ({ tag: "meta", attrs: { property: `og:${what}`, content }, injectTo: "head" as const })),
    ],
    generateBundle(_, bundle) {
      const emit = (fileName: string, source: string | Uint8Array) => this.emitFile({ type: "asset", fileName, source }), start = first(bundle, map);
      for (const { src } of manifest.icons) emit(src.slice(1), readFileSync(`${ICONS}/${src.split("/").at(-1)}`));
      emit("icons/apple-touch-icon.png", readFileSync(`${ICONS}/apple-touch-icon.png`));
      emit("manifest.webmanifest", JSON.stringify(manifest));
      emit(start.fileName, start.source);
      // The code and the Latin letters are kept at once; diagrams, the API's reader and other scripts' letters when they are first used.
      const ours = new Set<string>();
      const reach = (name: string) => {
        const file = bundle[name];
        if (ours.has(name) || file?.type !== "chunk" || file.moduleIds.some((m) => RARE.test(m))) return;
        ours.add(name);
        [...file.imports, ...file.dynamicImports].forEach(reach);
      };
      for (const file of Object.values(bundle)) if (file.type === "chunk" && file.isEntry) reach(file.fileName);
      const styles = (kept: boolean) => new Set(Object.values(bundle).flatMap((f) => (f.type === "chunk" && ours.has(f.fileName) === kept ? [...(f.viteMetadata?.importedCss ?? [])] : [])));
      const now = styles(true), later = new Set([...styles(false)].filter((name) => !now.has(name)));
      const files = Object.values(bundle).filter((f) => (f.type === "chunk" ? ours.has(f.fileName) : !later.has(f.fileName) && /\.(m?js|css|svg)$|-latin-wght-/.test(f.fileName)))
        .map((f) => `/${f.fileName}`).concat(`/${start.fileName}`).sort();
      const page = bundle["index.html"];
      // A test builds the style alone. Without a page there is nothing to keep.
      if (page?.type !== "asset") return;
      const version = named([...files, page.source, SERVED].join());
      emit("worker.js", `const APP = ${JSON.stringify({ version, files })};\n${readFileSync("worker.js", "utf8")}`);
    },
  };
}
