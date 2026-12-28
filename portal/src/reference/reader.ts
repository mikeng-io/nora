import type { ComponentType, ReactElement, ReactNode } from "react";
import SwaggerUI from "swagger-ui-dist/swagger-ui-es-bundle.js";
import "swagger-ui-dist/swagger-ui.css";
import "./reader.css";
import { sampled } from "../api/demo";
import { sampleFetch } from "../api/sample/fetch";

/** The contract document, as much of it as is looked at here. */
export type Described = { paths: Record<string, Record<string, { "x-nora-kind"?: string }>> };

/** Plain titles for the contract groups, so internal names like `door` and `intake` do not show as headings. */
export const GROUP_TITLES: Record<string, string> = {
  graph: "Graph",
  intake: "Actions and messages",
  presence: "Presence",
  files: "Files and documents",
  management: "Management",
  system: "System",
  voice: "Voice",
  music: "Music",
  "sign-in": "Sign-in",
  door: "Contract and live updates",
};

type ReactLike = {
  isValidElement(v: unknown): v is ReactElement<{ children?: ReactNode }>;
  createElement(type: unknown, props: Record<string, unknown> | null, ...children: unknown[]): ReactElement;
  cloneElement(el: ReactElement, props: Record<string, unknown> | null, ...children: unknown[]): ReactElement;
  Children: { map<T>(children: ReactNode, fn: (c: ReactNode) => T): T[] };
};

const sectionLayout = new WeakMap<object, unknown>();

/** Turns Swagger UI's own `<main>` into a `<section>`, since the page already stands inside `<main>`. */
function mainAsSection(node: ReactNode, R: ReactLike): ReactNode {
  if (!R.isValidElement(node)) return node;
  const props = node.props as Record<string, unknown>;
  // Swagger UI wraps `BaseLayout` in `WithErrorBoundary`, so the layout class sits one level inside it.
  if (props.targetName === "BaseLayout" && R.isValidElement(props.children)) {
    const inner = props.children as ReactElement<Record<string, unknown>>, Base = inner.type as new (...a: unknown[]) => { render(): ReactNode };
    if (typeof Base === "function" && Base.prototype?.render) {
      let Sub = sectionLayout.get(Base);
      if (!Sub) {
        Sub = class extends Base { render() { return mainAsSection(super.render(), R); } };
        sectionLayout.set(Base, Sub);
      }
      return R.cloneElement(node, null, R.createElement(Sub, inner.props));
    }
  }
  const kids = "children" in props && props.children !== undefined
    ? R.Children.map(props.children as ReactNode, (c) => mainAsSection(c, R))
    : undefined;
  if (node.type === "main") {
    const { children: _, ...rest } = props;
    return R.createElement("section", rest, ...(kids ?? []));
  }
  return kids ? R.cloneElement(node, null, ...kids) : node;
}

/** The page has its own first heading, so the document's title is a second one; and the list of servers is named by nothing. */
function named(node: ReactNode, R: ReactLike): ReactNode {
  if (!R.isValidElement(node)) return node;
  const { children, ...rest } = node.props as Record<string, unknown>;
  const kids = children === undefined ? [] : R.Children.map(children as ReactNode, (c) => named(c, R));
  if (node.type === "h1") return R.createElement("h2", rest, ...kids);
  if (node.type === "select" && rest.id === "servers") return R.cloneElement(node, { "aria-label": "Server" }, ...kids);
  return children === undefined ? node : R.cloneElement(node, null, ...kids);
}

/** What only reads. A change needs an id that is kept until it is answered, the person's name and often fresh proof, which only the portal's own
    way of sending has (src/api/submit.ts); the stream of notices never ends, and this page shows the document already. */
const READS = new Set(["list", "item", "sub_list", "sub_item", "query", "operation_record", "blob"]);
export const canTry = ({ paths }: Described, path: string, method: string) => READS.has(paths[path]?.[method]?.["x-nora-kind"] ?? "");

/** Draws the document into `box` until what it gives back is called. */
export function draw(box: Element, spec: Described): () => void {
  const domNode = box.appendChild(document.createElement("div")), hidden = () => () => null;
  SwaggerUI({
    domNode, spec,
    docExpansion: "none",
    defaultModelsExpandDepth: -1,
    supportedSubmitMethods: ["get", "post"],
    plugins: [
      { statePlugins: { spec: { wrapSelectors: { allowTryItOutFor: () => (_state, path, method) => canTry(spec, path, method) } } } },
      // The browser's session goes with every request by itself, and Nora refuses one that names a second way in.
      // Swagger UI's own `<main>` becomes a `<section>`, and contract group tags show plain titles.
      {
        wrapComponents: {
          authorizeBtn: hidden,
          authorizeOperationBtn: hidden,
          BaseLayout: (Original: new (...a: unknown[]) => { render(): ReactNode }, system: { React: ReactLike }) =>
            class extends Original { render() { return mainAsSection(super.render(), system.React); } },
          // The contract is OpenAPI 3.1, whose title has a component of its own.
          OAS31Info: (Original: (props: Record<string, unknown>) => ReactNode, system: { React: ReactLike }) =>
            (props: Record<string, unknown>) => named(Original(props), system.React),
          Servers: (Original: (props: Record<string, unknown>) => ReactNode, system: { React: ReactLike }) =>
            (props: Record<string, unknown>) => named(Original(props), system.React),
          DeepLink: (Original: ComponentType<Record<string, unknown>>, system: { React: ReactLike }) =>
            (props: { text?: unknown; [k: string]: unknown }) =>
              system.React.createElement(Original, typeof props.text === "string" && props.text in GROUP_TITLES ? { ...props, text: GROUP_TITLES[props.text] } : props),
        },
      },
    ],
    ...(sampled && { requestInterceptor: (request: object) => Object.assign(request, { userFetch: (url: string, init: RequestInit) => sampleFetch(new Request(new URL(url, location.origin), init)) }) }),
  });
  return () => domNode.remove();
}
