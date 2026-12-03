import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { createServer } from 'node:http';
import net from 'node:net';
import { listen, otlpSink, startInstrumented } from './otel-sink.mjs';

export const TRACE_ID = randomBytes(16).toString('hex');
export const CALLER_SPAN = randomBytes(8).toString('hex');
const TRACEPARENT = `00-${TRACE_ID}-${CALLER_SPAN}-01`;

function pgFrame(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length + 4);
  return Buffer.concat([Buffer.from(type), length, data]);
}

const pgReady = pgFrame('Z', Buffer.from('I'));

function postgresStub() {
  return net.createServer((socket) => {
    let pending = Buffer.alloc(0);
    let startup = true;
    socket.on('data', (data) => {
      pending = Buffer.concat([pending, data]);
      while (pending.length >= (startup ? 4 : 5)) {
        const length = pending.readUInt32BE(startup ? 0 : 1) + (startup ? 0 : 1);
        if (pending.length < length) return;
        const frame = pending.subarray(0, length);
        pending = pending.subarray(length);
        if (startup) {
          assert.equal(frame.readUInt32BE(4), 196608); // PostgreSQL protocol 3
          startup = false;
          socket.write(Buffer.concat([pgFrame('R', Buffer.alloc(4)), pgReady]));
        } else {
          assert.equal(frame.toString('utf8', 5), 'SELECT 1\0');
          socket.write(Buffer.concat([pgFrame('C', Buffer.from('SELECT 1\0')), pgReady]));
        }
      }
    });
  });
}

function redisStub() {
  return net.createServer((socket) => {
    let pending = '';
    socket.on('data', (data) => {
      pending += data.toString();
      for (;;) {
        const head = /^\*(\d+)\r\n/.exec(pending);
        if (!head) return;
        const args = [];
        let offset = head[0].length;
        for (let i = 0; i < Number(head[1]); i++) {
          const header = /^\$(\d+)\r\n/.exec(pending.slice(offset));
          if (!header) return;
          const start = offset + header[0].length;
          const end = start + Number(header[1]);
          if (pending.length < end + 2) return;
          args.push(pending.slice(start, end));
          offset = end + 2;
        }
        pending = pending.slice(offset);
        if (args[0] === 'CLIENT' && args[1] === 'SETINFO') socket.write('+OK\r\n');
        else if (args[0] === 'EVALSHA' && args.at(-1) === 'probe-event') {
          socket.write('*2\r\n$3\r\n1-0\r\n$11\r\nprobe-event\r\n');
        } else socket.write('-ERR unexpected command\r\n');
      }
    });
  });
}

export async function exerciseInstrumentation(t) {
  const mediaRequests = [];
  const mediaPort = await listen(createServer((req, res) => {
    mediaRequests.push({ url: req.url, headers: req.headers });
    res.end('media');
  }), t);
  const pgPort = await listen(postgresStub(), t);
  const redisPort = await listen(redisStub(), t);
  const sink = await otlpSink(t);
  const probe = startInstrumented(t, sink, [
    './testdata/otel-http-probe.mjs', String(redisPort), String(pgPort), String(mediaPort),
  ], { OTEL_NODE_ENABLED_INSTRUMENTATIONS: 'http,pg,redis,pino,runtime-node,undici' });
  try {
    const [port] = await Promise.race([
      once(probe.child, 'message', { signal: t.signal }),
      probe.result.then(() => assert.fail(probe.output())),
    ]);
    const res = await fetch(`http://127.0.0.1:${port}/v1/actions`, {
      method: 'POST',
      headers: { traceparent: TRACEPARENT, baggage: 'probe=context' },
      body: JSON.stringify({
        action_id: 'probe', op: 'typing',
        owner: { kind: 'event_receipt', id: 'probe-owner' }, request: {},
      }),
      signal: t.signal,
    });
    assert.equal(res.status, 200, (await res.clone().text()) + probe.output());
    assert.equal((await res.json()).state, 'confirmed');
  } finally {
    if (probe.child.kill('SIGTERM')) assert.deepEqual(await probe.result, [143, null], probe.output());
  }

  return { sink, mediaRequests, mediaPort, output: probe.output() };
}
