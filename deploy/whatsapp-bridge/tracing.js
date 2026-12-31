// Spans of the durable capture path, over OTLP/HTTP; a null object without an endpoint
// (OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, or OTEL_EXPORTER_OTLP_ENDPOINT and /v1/traces).
// docs/operations/bridge-operations.md has the contract: one message is one trace.
import { context, trace, SpanKind, SpanStatusCode } from '@opentelemetry/api';
import { TracerProvider, BatchSpanProcessor } from '@opentelemetry/sdk-trace';
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-http';
import { resourceFromAttributes } from '@opentelemetry/resources';
import { ATTR_SERVICE_NAME } from '@opentelemetry/semantic-conventions';
import { agentOf } from './obs.js';

// W3C traceparent: version (not ff), 32-hex trace id, 16-hex span id, flags.
// All-zero ids are spec-invalid — a zero context is not a link.
const TRACEPARENT = /^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$/;
const ZERO32 = '0'.repeat(32);
const ZERO16 = '0'.repeat(16);

const KINDS = {
  producer: SpanKind.PRODUCER, consumer: SpanKind.CONSUMER,
  client: SpanKind.CLIENT, internal: SpanKind.INTERNAL,
};

// The ONLY keys a span may carry. Ids, names, bodies, URLs and hostnames
// are deliberately absent — attributes are telemetry, not evidence bags.
const ATTR_ALLOWLIST = new Set([
  'nora.trace_kind',
  'messaging.system',
  'messaging.destination',
  'bridge.op',
  'bridge.owner_kind',
  'bridge.action.state',
  'bridge.custody.kind',
  'bridge.media.size',
]);
const MAX_ATTR_VALUE = 120;

// A span error is a category, not an exception: `timeout`, `enqueue_failed`,
// `{type:'intake', reason:'timeout'}` — bounded ascii labels only.
const SAFE_LABEL = /^[a-z][a-z0-9_.:-]{0,63}$/i;

export function parseTraceparent(tp) {
  const m = TRACEPARENT.exec(String(tp || ''));
  if (!m || m[1] === 'ff') return null;
  if (m[2] === ZERO32 || m[3] === ZERO16) return null;
  return { traceId: m[2], spanId: m[3], traceFlags: parseInt(m[4], 16), isRemote: true };
}

/** traceparent string -> OTel Link, or null when the context isn't valid. */
function linkOf(tp) {
  const ctx = parseTraceparent(tp);
  return ctx ? { context: ctx } : null;
}

function sanitizeAttributes(attrs) {
  const out = {};
  if (!attrs || typeof attrs !== 'object') return out;
  for (const [k, v] of Object.entries(attrs)) {
    if (!ATTR_ALLOWLIST.has(k)) continue;
    if (typeof v === 'string') out[k] = v.slice(0, MAX_ATTR_VALUE);
    else if (typeof v === 'number' && Number.isFinite(v)) out[k] = v;
    else if (typeof v === 'boolean') out[k] = v;
    // every other type (objects, Errors, undefined) drops silently
  }
  return out;
}

function safeReason(err) {
  if (err == null) return null;
  if (typeof err === 'string' && SAFE_LABEL.test(err)) return err;
  if (typeof err === 'object' && !Array.isArray(err)) {
    const type = SAFE_LABEL.test(String(err.type || '')) ? String(err.type) : 'error';
    const reason = SAFE_LABEL.test(String(err.reason || '')) ? String(err.reason) : 'failed';
    return `${type}:${reason}`;
  }
  return 'failed';
}

function wrap(span) {
  return {
    span,
    setAttribute(k, v) {
      try {
        const clean = sanitizeAttributes({ [k]: v });
        if (k in clean) span.setAttribute(k, clean[k]);
      } catch { /* attr bugs must not break capture */ }
    },
    spanContext() { return span.spanContext(); },
    /** `err` is a safe reason label, NEVER the exception object. */
    end(err) {
      try {
        const reason = safeReason(err);
        if (reason) {
          span.setStatus({ code: SpanStatusCode.ERROR, message: reason });
          span.setAttribute('error.type', reason);
        }
        span.end();
      } catch { /* tracing must never throw into the capture path */ }
    },
  };
}

export function otlpEndpoint(env = process.env) {
  if (env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT) return env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT;
  const base = env.OTEL_EXPORTER_OTLP_ENDPOINT;
  return base ? `${base.replace(/\/+$/, '')}/v1/traces` : '';
}

/**
 * `exporter` may be injected (tests pass InMemorySpanExporter); otherwise
 * `endpoint`/`env` drive the OTLP exporter. Returns null when disabled.
 */
export function initTracing({ serviceName, endpoint, exporter, env } = {}) {
  const url = endpoint ?? otlpEndpoint(env);
  if (!exporter && !url) return null;
  const provider = new TracerProvider({
    resource: resourceFromAttributes({
      [ATTR_SERVICE_NAME]: serviceName || env?.OTEL_SERVICE_NAME || 'whatsapp-bridge',
      ...((env || process.env).OTEL_SERVICE_VERSION
        ? { 'service.version': (env || process.env).OTEL_SERVICE_VERSION } : {}),
      ...agentOf(env),
    }),
    spanProcessors: [new BatchSpanProcessor({ exporter: exporter || new OTLPTraceExporter({ url }) })],
  });
  const tracer = provider.getTracer('whatsapp-bridge');
  // Spans must be roots unless a parent is explicitly named — never inherit
  // whatever ambient context a caller happens to hold.
  const ROOT = trace.deleteSpan(context.active());

  return {
    provider,
    // `parent` and `links` are traceparent strings; `attributes` pass an allowlist.
    startSpan(name, { parent = null, links = [], attributes = {}, kind = 'internal' } = {}) {
      const spanCtx = parseTraceparent(parent);
      const ctx = spanCtx ? trace.setSpanContext(ROOT, spanCtx) : ROOT;
      const otelLinks = (Array.isArray(links) ? links : []).map(linkOf).filter(Boolean);
      return wrap(tracer.startSpan(name, {
        kind: KINDS[kind] || SpanKind.INTERNAL,
        links: otelLinks,
        attributes: sanitizeAttributes(attributes),
      }, ctx));
    },
    /** Format a span context as a W3C traceparent — the envelope lineage. */
    traceparent(spanCtx) {
      if (!spanCtx || !spanCtx.traceId || !spanCtx.spanId) return null;
      if (spanCtx.traceId === ZERO32 || spanCtx.spanId === ZERO16) return null;
      return `00-${spanCtx.traceId}-${spanCtx.spanId}-${(spanCtx.traceFlags ?? 1).toString(16).padStart(2, '0')}`;
    },
    async flush() { try { await provider.forceFlush(); } catch { /* best-effort */ } },
    async shutdown() { try { await provider.shutdown(); } catch { /* best-effort */ } },
  };
}
