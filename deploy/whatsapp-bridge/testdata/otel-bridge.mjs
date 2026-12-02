import assert from 'node:assert/strict';
import { once } from 'node:events';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { otlpSink, startInstrumented } from './otel-sink.mjs';

export async function startBridge(t, { paired = false } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'wa-otel-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  if (paired) writeFileSync(join(dir, 'creds.json'), '{}');
  let stop;
  t.after(() => stop?.());
  const sink = await otlpSink(t);
  const probe = startInstrumented(t, sink, [
    '--import', './testdata/baileys-stub.mjs', 'bridge.js', '--port', '0', '--session', dir,
  ], { NORA_BRIDGE_TOKEN: 'bridge-test-token' });
  const { child, result } = probe;
  stop = async () => {
    if (child.kill('SIGTERM')) assert.deepEqual(await result, [143, null], probe.output());
  };
  const exited = result.then(() => assert.fail(probe.output()));
  const lines = createInterface({ input: child.stdout });
  const port = new Promise((resolve) => {
    lines.on('line', (line) => {
      const match = /listening on 0\.0\.0\.0:(\d+)/.exec(line);
      if (match) resolve(Number(match[1]));
    });
  });
  const ready = paired ? once(child, 'message', { signal: t.signal }) : Promise.resolve([]);
  const [httpPort, [message]] = await Promise.race([Promise.all([port, ready]), exited]);
  if (paired) assert.equal(message, 'socket-ready');
  return {
    sink, stop,
    async send(command) {
      const response = once(child, 'message', { signal: t.signal });
      child.send(command);
      const [message] = await Promise.race([response, exited]);
      assert.equal(message, command);
    },
    async get(path) {
      return fetch(`http://127.0.0.1:${httpPort}${path}`, {
        headers: { authorization: 'Bearer bridge-test-token' },
        signal: t.signal,
      });
    },
  };
}
