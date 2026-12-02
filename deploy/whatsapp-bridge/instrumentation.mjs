import { register } from 'node:module';
import { getNodeAutoInstrumentations } from '@opentelemetry/auto-instrumentations-node';
import { NodeSDK } from '@opentelemetry/sdk-node';

register('@opentelemetry/instrumentation/hook.mjs', import.meta.url);

process.env.OTEL_NODE_ENABLED_INSTRUMENTATIONS ??= 'http,pg,redis,pino,runtime-node';
process.env.OTEL_SEMCONV_STABILITY_OPT_IN ??= 'http,database';

// The bridge has no first-party HTTP client. Baileys' HTTP and fetch requests
// go upstream, where neither trace context nor baggage may leave the bridge.
const sdk = new NodeSDK({
  instrumentations: getNodeAutoInstrumentations({
    '@opentelemetry/instrumentation-http': {
      ignoreOutgoingRequestHook: () => true,
      ignoreIncomingRequestHook: (req) => req.url?.split('?')[0] === '/health',
    },
    '@opentelemetry/instrumentation-undici': { enabled: false },
    '@opentelemetry/instrumentation-redis': {
      dbStatementSerializer: (command) => command,
    },
  }),
});

sdk.start();

async function shutdown() {
  try {
    await sdk.shutdown();
  } catch {
    process.stderr.write('OpenTelemetry shutdown failed\n');
  }
}

process.once('beforeExit', shutdown);
for (const [signal, code] of [['SIGINT', 130], ['SIGTERM', 143]]) {
  process.once(signal, async () => {
    await shutdown();
    process.exit(code);
  });
}
