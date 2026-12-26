// Wake-gate seam codec, the JS half of deploy/voice-wake/wakegate/codec.py: one wire format, see TRANSPORT.md.
// Frame:  [u32be payload_len][u8 user_id_len][user_id utf8][pcm bytes]
// Hello:  [u32be payload_len][u8 0][guild_id utf8]["\n"][channel_id utf8]["\n"][token utf8]

// A pump writes one hello when it connects, as it carries one guild and one room for its lifetime. Ids are
// digits and hold no newline, so the first two newlines always separate; an empty user id marks the hello,
// because no real speaker has one.
export function encodeHello(guildId, channelId, token) {
  const [id, channel] = [['guildId', guildId], ['channelId', channelId]].map(([name, value]) => {
    const bytes = Buffer.from(String(value ?? ''), 'utf8');
    if (!bytes.length) throw new Error(`a hello frame needs a ${name}`);
    if (bytes.length > 255) throw new Error(`${name} too long for frame`);
    if (bytes.includes(0x0a)) throw new Error(`${name} must not contain a newline`);
    return bytes;
  });
  const secret = Buffer.from(String(token ?? ''), 'utf8');
  if (!secret.length) throw new Error('a hello frame needs the service token');
  if (secret.length > 256) throw new Error('service token too long for hello');
  const payload = Buffer.concat([Buffer.from([0]), id, Buffer.from('\n'), channel, Buffer.from('\n'), secret]);
  const header = Buffer.alloc(4);
  header.writeUInt32BE(payload.length, 0);
  return Buffer.concat([header, payload]);
}

export function encodeFrame(userId, pcm) {
  const id = Buffer.from(String(userId), 'utf8');
  // An empty userId would encode as the HELLO marker and be swallowed by the
  // parser as a guild announcement.
  if (!id.length) throw new Error('userId must not be empty (0 is the hello marker)');
  if (id.length > 255) throw new Error('userId too long for frame');
  const payload = Buffer.concat([Buffer.from([id.length]), id, pcm]);
  const header = Buffer.alloc(4);
  header.writeUInt32BE(payload.length, 0);
  return Buffer.concat([header, payload]);
}

// Feed it any TCP chunks: onFrame(userId, pcm) is called for each whole audio frame, and onHello(guildId,
// channelId, token) for the hello, whose token the wake gate judges and this parser does not.
export function createFrameParser(onFrame, onHello = () => {}) {
  let buf = Buffer.alloc(0);
  return function feed(chunk) {
    buf = buf.length ? Buffer.concat([buf, chunk]) : chunk;
    for (;;) {
      if (buf.length < 4) return;
      const payloadLen = buf.readUInt32BE(0);
      if (buf.length < 4 + payloadLen) return;
      const payload = buf.subarray(4, 4 + payloadLen);
      // A zero-length payload has no length byte at all. JS read `payload[0]`
      // as `undefined` and fell through to emit a phantom frame for the empty
      // speaker; Python raised IndexError, which its caller turns into a
      // dropped CONNECTION. Two implementations of one format disagreeing
      // about what a frame is — and neither failing closed.
      if (payloadLen < 1) {
        buf = buf.subarray(4 + payloadLen);
        continue;
      }
      const idLen = payload[0];
      if (idLen === 0) {
        const [guildId, channelId = '', ...rest] = payload.subarray(1).toString('utf8').split('\n');
        buf = buf.subarray(4 + payloadLen);
        if (guildId) onHello(guildId, channelId, rest.join('\n'));
        continue;
      }
      const userId = payload.subarray(1, 1 + idLen).toString('utf8');
      const pcm = payload.subarray(1 + idLen);
      buf = buf.subarray(4 + payloadLen);
      onFrame(userId, pcm);
    }
  };
}
