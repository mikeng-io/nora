import pino from 'pino';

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
});

export function jlog(event, fields = {}) {
  const level = event === 'capture.halt' || event === 'capture.drain_error' ? 'warn' : 'info';
  logger[level]({ event, ...fields }, event);
}
