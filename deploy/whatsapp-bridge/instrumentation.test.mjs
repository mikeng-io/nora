import assert from 'node:assert/strict';
import { test } from 'node:test';
import { attributes } from './testdata/otel-sink.mjs';
import { CALLER_SPAN, TRACE_ID, exerciseInstrumentation } from './testdata/exercise-instrumentation.mjs';

test('ESM preload exports HTTP, Postgres, Redis, Pino and runtime metrics over OTLP', { timeout: 15000 }, async (t) => {
  const { sink, output } = await exerciseInstrumentation(t);
  const spans = sink.spans();
  const server = spans.find((span) => span.scope === '@opentelemetry/instrumentation-http' && span.kind === 2);
  const delivery = spans.find((span) => span.name === 'bridge.delivery');
  assert.equal(server?.traceId, TRACE_ID);
  assert.equal(server.parentSpanId, CALLER_SPAN);
  assert.equal(delivery?.traceId, TRACE_ID);
  assert.equal(delivery.parentSpanId, server.spanId);
  for (const [database, command] of [['postgresql', 'SELECT'], ['redis', 'EVALSHA']]) {
    const span = spans.find((candidate) => {
      const attrs = attributes(candidate.attributes);
      return attrs['db.system.name'] === database && candidate.name.includes(command);
    });
    assert.ok(span, `${database}: ${JSON.stringify(spans.map(({ name, attributes }) => ({ name, attributes })))}`);
    assert.equal(span.traceId, TRACE_ID);
    assert.equal(span.parentSpanId, delivery.spanId);
  }
  const log = sink.logs().find(({ body }) => body.stringValue === 'instrumented bridge action');
  assert.equal(log?.traceId, TRACE_ID);
  assert.equal(log.spanId, delivery.spanId);
  const logAttrs = attributes(log.attributes);
  assert.match(output, /instrumented bridge action/);
  for (const [key, value] of [
    ['gen_ai.conversation.id', 'synthetic-chat-jid'],
    ['messaging.message.id', 'synthetic-message-id'],
    ['user.id', 'synthetic-sender-jid'],
  ]) {
    assert.equal(logAttrs[key], value);
    assert.ok(!output.includes(value));
  }
  assert.equal(attributes(server.resource.attributes)['service.version'], 'synthetic-build');
  assert.ok(sink.metrics().some(({ name }) => name.startsWith('nodejs.eventloop.')));

});
