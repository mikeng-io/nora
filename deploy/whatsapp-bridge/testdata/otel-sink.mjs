import { createServer } from 'node:http';
import { once } from 'node:events';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

export async function listen(server, t) {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise((resolve) => server.close(resolve)));
  return server.address().port;
}

export async function otlpSink(t) {
  const packets = { '/v1/traces': [], '/v1/logs': [], '/v1/metrics': [] };
  const server = createServer(async (req, res) => {
    if (req.method !== 'POST' || !Object.hasOwn(packets, req.url)) {
      res.writeHead(404).end();
      return;
    }
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    packets[req.url].push(JSON.parse(Buffer.concat(chunks)));
    res.writeHead(200, { 'content-type': 'application/json' }).end('{}');
  });
  const port = await listen(server, t);
  return {
    endpoint: `http://127.0.0.1:${port}`,
    spans: () => packets['/v1/traces'].flatMap(({ resourceSpans }) => resourceSpans)
      .flatMap(({ scopeSpans, resource }) => scopeSpans.flatMap(({ scope, spans }) =>
        spans.map((span) => ({ ...span, scope: scope.name, resource })))),
    logs: () => packets['/v1/logs'].flatMap(({ resourceLogs }) => resourceLogs)
      .flatMap(({ scopeLogs }) => scopeLogs.flatMap(({ logRecords }) => logRecords)),
    metrics: () => packets['/v1/metrics'].flatMap(({ resourceMetrics }) => resourceMetrics)
      .flatMap(({ scopeMetrics }) => scopeMetrics.flatMap(({ metrics }) => metrics)),
  };
}

export function startInstrumented(t, sink, args, extraEnv = {}) {
  const env = Object.fromEntries(Object.entries(process.env)
    .filter(([key]) => !/^(OTEL_|NORA_|DATABASE_URL$|NODE_OPTIONS$)/.test(key)));
  const child = spawn(process.execPath, ['--import', './instrumentation.mjs', ...args], {
    cwd: fileURLToPath(new URL('..', import.meta.url)),
    env: {
      ...env,
      OTEL_EXPORTER_OTLP_ENDPOINT: sink.endpoint,
      OTEL_EXPORTER_OTLP_PROTOCOL: 'http/json',
      OTEL_SERVICE_NAME: 'whatsapp-bridge',
      OTEL_RESOURCE_ATTRIBUTES: 'service.namespace=nora,service.version=synthetic-build',
      ...extraEnv,
    },
    stdio: ['ignore', 'pipe', 'pipe', 'ipc'],
  });
  const result = once(child, 'close');
  let output = '';
  for (const pipe of [child.stdout, child.stderr]) pipe.on('data', (data) => { output += data; });
  t.signal.addEventListener('abort', () => child.kill('SIGKILL'), { once: true });
  return { child, result, output: () => output };
}

export function attributes(entries) {
  return Object.fromEntries(entries.map(({ key, value }) => [key, Object.values(value)[0]]));
}
