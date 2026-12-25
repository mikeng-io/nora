/** What this portal uses of Swagger UI, which comes without types. */
declare module "swagger-ui-dist/swagger-ui-es-bundle.js" {
  type Hidden = () => () => null;
  export interface Options {
    domNode: Element;
    spec: object;
    validatorUrl: null;
    docExpansion: "none";
    defaultModelsExpandDepth: number;
    supportedSubmitMethods: string[];
    requestInterceptor?: (request: object) => object;
    plugins: { wrapComponents?: Record<string, Hidden>; statePlugins?: { spec: { wrapSelectors: { allowTryItOutFor: () => (state: unknown, path: string, method: string) => boolean } } } }[];
  }
  export default function SwaggerUI(options: Options): unknown;
}
