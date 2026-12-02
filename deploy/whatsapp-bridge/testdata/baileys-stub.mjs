import { registerHooks } from 'node:module';
import { EventEmitter } from 'node:events';

const bridge = new URL('../bridge.js', import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === '@whiskeysockets/baileys' && context.parentURL === bridge) {
      return { url: import.meta.url, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

export * from '@whiskeysockets/baileys';

export async function useMultiFileAuthState() {
  return { state: {}, saveCreds() {} };
}

export async function fetchLatestBaileysVersion() {
  return { version: [2, 3000, 1], isLatest: true };
}

export function makeWASocket({ logger }) {
  const ev = new EventEmitter();
  const log = logger.child({ scope: 'socket' });
  const receive = (command) => {
    if (command === 'open') {
      ev.emit('connection.update', { connection: 'open' });
    } else if (command === 'close') {
      ev.emit('connection.update', {
        connection: 'close', lastDisconnect: { error: { output: { statusCode: 405 } } },
      });
      process.off('message', receive);
    } else if (command === 'log') {
      log.info('synthetic transport info');
      log.warn({
        token: 'synthetic transport secret',
        node: 'synthetic raw stanza',
        err: new Error('synthetic raw error'),
      }, 'synthetic transport warning');
    }
    process.send(command);
  };
  process.on('message', receive);
  setImmediate(() => process.send('socket-ready'));
  return { ev };
}
