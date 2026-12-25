// The library, but for its socket: this one speaks to `control.mjs`, which stands in for WhatsApp's
// servers and outlives the bridge. A message is still built by the library itself.
import { EventEmitter } from 'node:events';
import http from 'node:http';
import { createInterface } from 'node:readline';

import { generateWAMessage } from '@whiskeysockets/baileys';

import { MEMBERS, ROOM } from './world.mjs';

export * from '@whiskeysockets/baileys';

const SERVERS = process.env.STAND_IN_WHATSAPP;
const failure = (message, statusCode) => Object.assign(new Error(message), { output: { statusCode } });

export const fetchLatestWaWebVersion = async () => ({ version: [2, 3000, 1], isLatest: true });

async function tell(path, told = {}) {
  const answer = await fetch(SERVERS + path, { method: 'POST', body: JSON.stringify(told) });
  if (!answer.ok) throw failure('refused', answer.status);
}

export function makeWASocket({ auth, logger }) {
  const { creds } = auth;
  const sock = { ev: new EventEmitter(), user: null };
  let over = false;
  const close = (statusCode) => {
    if (over) return;
    over = true;
    stream.destroy();
    sock.ev.emit('connection.update', { connection: 'close', lastDisconnect: { error: failure('closed', statusCode) } });
  };
  const hear = {
    open: () => {
      sock.user = creds.me;
      sock.ev.emit('connection.update', { connection: 'open' });
      void tell('/whatsapp/open').catch(() => {});
    },
    code: ({ qr }) => sock.ev.emit('connection.update', { qr }),
    scanned: ({ me, seconds }) => {
      creds.me = me;
      sock.ev.emit('creds.update', { me });
      setTimeout(() => close(515), seconds * 1000);
    },
    message: ({ message }) => sock.ev.emit('messages.upsert', { type: 'notify', messages: [message] }),
    signedOut: () => close(401),
  };
  const stream = http.get(`${SERVERS}/whatsapp/events?${creds.me ? 'account' : 'link'}`, (answer) => {
    const lines = createInterface({ input: answer });
    lines.on('line', (line) => {
      const event = JSON.parse(line);
      hear[event.type](event);
    });
    lines.on('error', () => close(428));
    answer.on('close', () => close(428));
  });
  stream.on('error', () => close(428));

  /** What happened is happened, also where the answer to it never comes. */
  const effect = async (jid, what, id = null, about = null) => {
    try {
      await tell('/whatsapp/effect', { jid, what, id, about });
    } catch {
      throw failure('Connection Closed', 428);
    }
  };
  return Object.assign(sock, {
    async sendMessage(jid, content, options = {}) {
      const message = await generateWAMessage(jid, content, { logger, userJid: creds.me.id,
        upload: async () => ({ mediaUrl: 'https://example.invalid/file', directPath: '/file' }), ...options });
      const quoted = Object.values(message.message).find((part) => part?.contextInfo)?.contextInfo.quotedMessage;
      await effect(jid, Object.keys(content)[0], message.key.id,
        { quotes: quoted ? Object.values(quoted)[0]?.text ?? Object.values(quoted)[0] : null, key: content.react?.key ?? null });
      return message;
    },
    sendPresenceUpdate: (what, jid) => effect(jid, what),
    async groupMetadata(jid) {
      if (jid !== ROOM) throw failure('item-not-found', 404);
      return { id: ROOM, subject: 'Sample', size: MEMBERS.length, participants: MEMBERS };
    },
    end: () => close(428),
  });
}
