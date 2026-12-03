import assert from 'node:assert/strict';
import { once } from 'node:events';
import http from 'node:http';
import pg from 'pg';
import { Agent } from 'undici';
import { createClient } from 'redis';
import { getHttpStream } from '@whiskeysockets/baileys';
import { createV1 } from '../actions.js';
import { logger } from '../obs.js';
import { StreamProducer } from '../queue.js';

const [redisPort, pgPort, mediaPort] = process.argv.slice(2).map(Number);
const db = new pg.Client({ host: '127.0.0.1', port: pgPort, user: 'probe', database: 'probe' });
const redis = createClient({ url: `redis://127.0.0.1:${redisPort}` });
const lookup = (_hostname, _options, callback) =>
  callback(null, [{ address: '127.0.0.1', family: 4 }]);
const mediaDispatcher = new Agent({ connect: { lookup } });
const producer = new StreamProducer(redis, 'nq:in:whatsapp:probe');
await db.connect();
await redis.connect();

async function reserve() {
  const result = await db.query('SELECT 1');
  assert.equal(result.command, 'SELECT');
  const queued = await producer.enqueue({ event_id: 'probe-event', source_key: 'probe-source' });
  assert.equal(queued.streamId, '1-0');
  const media = await getHttpStream(`http://mmg.whatsapp.net:${mediaPort}/media`, {
    dispatcher: mediaDispatcher,
  });
  for await (const _chunk of media) { /* consume the body */ }
  await new Promise((resolve, reject) => {
    http.get({
      hostname: 'mmg.whatsapp.net', port: mediaPort, path: '/native-http',
      lookup,
    }, (res) => {
      res.resume();
      res.once('end', resolve);
    }).on('error', reject);
  });
  logger.info({
    'gen_ai.conversation.id': 'synthetic-chat-jid',
    'messaging.message.id': 'synthetic-message-id',
    'user.id': 'synthetic-sender-jid',
  }, 'instrumented bridge action');
  return { verdict: 'replay', row: { action_id: 'probe', state: 'confirmed' } };
}

const handle = createV1({ store: {
  async reserve() {
    try {
      return await reserve();
    } catch (err) {
      console.error(err);
      throw err;
    }
  },
}, ctx: {} });
const server = http.createServer(async (req, res) => {
  await handle(req, res, new URL(req.url, 'http://bridge'));
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
process.send(server.address().port);
