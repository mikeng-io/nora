import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import { context, propagation, ROOT_CONTEXT, SpanKind, SpanStatusCode, trace } from '@opentelemetry/api';
import { AsyncLocalStorageContextManager } from '@opentelemetry/context-async-hooks';
import { W3CTraceContextPropagator } from '@opentelemetry/core';
import { InMemorySpanExporter, SimpleSpanProcessor, TracerProvider } from '@opentelemetry/sdk-trace';
import { createPipeline } from './pipeline.js';
import { Journal } from './journal.js';
import { exerciseInstrumentation } from './testdata/exercise-instrumentation.mjs';

const exporter = new InMemorySpanExporter();
const provider = new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter })] });
trace.setGlobalTracerProvider(provider);
context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
propagation.setGlobalPropagator(new W3CTraceContextPropagator());
after(() => provider.shutdown());

test('the journal and Redis envelope name the capture root, and a publish retry is its child', async (t) => {
  exporter.reset();
  const dir = mkdtempSync(join(tmpdir(), 'wa-trace-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const journal = new Journal(join(dir, 'journal.log'));
  const published = [];
  let attempts = 0;
  const pipeline = createPipeline({
    accountKey: 'probe', correlationKey: Buffer.alloc(32, 0xa1), keyVersion: 1,
    journal, projection: { revision: 1, admitted: () => true },
    producer: {
      async enqueue(envelope) {
        attempts += 1;
        if (attempts === 1) throw new Error('synthetic exception detail');
        published.push(envelope);
        return { streamId: '1-0', eventId: envelope.event_id };
      },
    },
  });
  const eventId = await pipeline.capture({
    type: 'message', id: 'probe-stanza', chat_jid: '1001@g.us', is_group: true,
    from_me: false, sender_jid: '1002@s.whatsapp.net', sender_phone: '+1002',
    text: 'synthetic message', timestamp_ms: 1730300000000, media: [],
  });
  await pipeline.pump();
  const committed = journal.recover().find(({ envelope }) => envelope?.event_id === eventId).envelope;
  assert.deepEqual(published.map(({ trace }) => trace), [committed.trace]);
  const parent = trace.getSpanContext(propagation.extract(ROOT_CONTEXT, committed.trace));
  const spans = exporter.getFinishedSpans();
  const capture = spans.find((span) => span.name === 'send nq:in:whatsapp:probe' && !span.parentSpanContext);
  assert.equal(capture?.kind, SpanKind.PRODUCER);
  assert.equal(capture.attributes['messaging.system'], 'redis');
  assert.equal(capture.attributes['messaging.operation.type'], 'send');
  assert.equal(capture.attributes['messaging.destination.name'], 'nq:in:whatsapp:probe');
  assert.equal(parent?.traceId, capture.spanContext().traceId);
  assert.equal(parent.spanId, capture.spanContext().spanId);

  const publish = spans.filter((span) => span.name === capture.name && span.parentSpanContext);
  assert.equal(publish.length, 2);
  for (const attempt of publish) {
    assert.equal(attempt.kind, SpanKind.PRODUCER);
    assert.equal(attempt.attributes['messaging.operation.type'], 'send');
    assert.equal(attempt.spanContext().traceId, parent.traceId);
    assert.equal(attempt.parentSpanContext?.spanId, parent.spanId);
  }
  assert.equal(publish[0].status.code, SpanStatusCode.ERROR);
  assert.equal(publish[0].attributes['error.type'], 'enqueue_failed');
  assert.equal(JSON.stringify(publish[0].attributes).includes('synthetic exception detail'), false);
  assert.deepEqual(publish[0].links, []);
  assert.equal(publish[1].links[0]?.context.spanId, publish[0].spanContext().spanId);
});

test('no traceparent to a whatsapp media host', { timeout: 15000 }, async (t) => {
  const { mediaRequests, mediaPort, sink } = await exerciseInstrumentation(t);
  assert.ok(sink.spans().some(({ name, parentSpanId }) => name === 'bridge.delivery' && parentSpanId));
  assert.deepEqual(mediaRequests.map(({ url, headers }) => [url, headers.host]), [
    ['/media', `mmg.whatsapp.net:${mediaPort}`],
    ['/native-http', `mmg.whatsapp.net:${mediaPort}`],
  ]);
  for (const { headers } of mediaRequests) {
    assert.equal(headers.traceparent, undefined);
    assert.equal(headers.baggage, undefined);
  }
});
