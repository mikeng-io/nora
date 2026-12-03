import pino from 'pino';

export const logIdentifier = Object.freeze({
  conversation: 'gen_ai.conversation.id',
  message: 'messaging.message.id',
  user: 'user.id',
});

// Pino's OTLP instrumentation receives the original record. Keep platform
// identifiers out of the separate container log.
const stdout = {
  write(line) {
    const record = JSON.parse(line);
    for (const key of Object.values(logIdentifier)) delete record[key];
    process.stdout.write(JSON.stringify(record) + '\n');
  },
};

export const logger = pino({
  // Baileys warnings can carry raw stanzas, key material and exception text.
  // Keep the warning's message and bounded diagnostics at the source.
  redact: {
    paths: [
      'authorization', 'headers.authorization', 'req.headers.authorization',
      'cookie', 'headers.cookie', 'password', 'token', 'credentials',
      'creds', 'auth', 'key', 'mediaKey', 'messageSecret',
      'node', 'child', 'reasonNode', 'fullErrorNode', 'payloadNode', 'attrs', 'data', 'content',
      'err', 'error', 'errors', 'e', 'trace', 'uploadError', 'ackErr',
      '*.password', '*.token', '*.creds', '*.private', '*.privateKey',
    ],
    remove: true,
  },
}, stdout);

export function jlog(event, fields = {}) {
  const level = event === 'capture.halt' || event === 'capture.drain_error' ? 'warn' : 'info';
  logger[level]({ event, ...fields }, event);
}
