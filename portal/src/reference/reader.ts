// Swagger UI as the portal wants it: reads can be tried, changes are only described, and nobody but Nora is asked.
import SwaggerUI from "swagger-ui-dist/swagger-ui-es-bundle.js";
import "swagger-ui-dist/swagger-ui.css";
import "./reader.css";
import { sampled } from "../api/demo";
import { sampleFetch } from "../api/sample/fetch";

/** The contract document, as much of it as is looked at here. */
export type Described = { paths: Record<string, Record<string, { "x-nora-kind"?: string }>> };

/** What only reads. A change needs an id that is kept until it is answered, the person's name and often fresh proof, which only the portal's own
    way of sending has (src/api/submit.ts); the stream of notices never ends, and this page shows the document already. */
const READS = new Set(["list", "item", "sub_list", "sub_item", "query", "operation_record", "blob"]);
export const canTry = ({ paths }: Described, path: string, method: string) => READS.has(paths[path]?.[method]?.["x-nora-kind"] ?? "");

/** Draws the document into `box` until what it gives back is called. */
export function draw(box: Element, spec: Described): () => void {
  const domNode = box.appendChild(document.createElement("div")), hidden = () => () => null;
  SwaggerUI({
    domNode, spec,
    validatorUrl: null, // else a service of Swagger's is asked whether the document is valid
    docExpansion: "none",
    defaultModelsExpandDepth: -1,
    supportedSubmitMethods: ["get", "post"],
    plugins: [
      { statePlugins: { spec: { wrapSelectors: { allowTryItOutFor: () => (_state, path, method) => canTry(spec, path, method) } } } },
      // The browser's session goes with every request by itself, and Nora refuses one that names a second way in.
      { wrapComponents: { authorizeBtn: hidden, authorizeOperationBtn: hidden } },
    ],
    ...(sampled && { requestInterceptor: (request: object) => Object.assign(request, { userFetch: (url: string, init: RequestInit) => sampleFetch(new Request(new URL(url, location.origin), init)) }) }),
  });
  return () => domNode.remove();
}
