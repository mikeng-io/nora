/** What this portal uses of Swagger UI, which comes without types. */
declare module "swagger-ui-dist/swagger-ui-es-bundle.js" {
  type Wrap = (...args: never[]) => unknown;
  export interface Options {
    domNode: Element;
    spec: object;
    docExpansion: "none";
    defaultModelsExpandDepth: number;
    supportedSubmitMethods: string[];
    requestInterceptor?: (request: object) => object;
    plugins: { wrapComponents?: Record<string, Wrap>; statePlugins?: { spec: { wrapSelectors: { allowTryItOutFor: () => (state: unknown, path: string, method: string) => boolean } } } }[];
  }
  export default function SwaggerUI(options: Options): unknown;
}
