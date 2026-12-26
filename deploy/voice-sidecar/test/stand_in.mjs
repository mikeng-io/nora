// The controller as a process of its own over stand-ins for Discord, for whoever tests against it from another
// language. It prints one line of JSON: where it answers, whom it knows and its control,
// which is the address the API's suite asks for its effects and has it lose answers (tests/README.md).
import http from 'node:http';

import { realClock } from '../src/outbox.mjs';
import { CHANNEL, GUILD, makeHarness, NARROW, OTHER, OWNER } from './helpers.mjs';

const state = { effects: 0, next: null, holdSpeech: false, statePath: undefined };
let h;

async function start({ join }) {
  h = await makeHarness({ clock: realClock, statePath: state.statePath });
  state.statePath = h.statePath;
  h.player.on('playing', () => {
    const speech = h.player.current?.audio;
    if (speech && !state.holdSpeech) setImmediate(h.player.finish);
  });
  if (join) await h.join(CHANNEL); // before anything is counted, as nobody asked for it
  const does = h.core.effect;
  h.core.effect = async (body) => {
    const said = await does(body);
    if (said.outcome !== 'complete') return said;
    state.effects += 1;
    const next = state.next;
    state.next = null;
    if (next === 'lose') await new Promise(() => {}); // it waits for its answer until it is ended
    if (next === 'break') throw new Error('the connection broke');
    return said;
  };
  return `http://127.0.0.1:${h.port}`;
}

const does = new Map(Object.entries({
  '/effects': async () => ({ effects: state.effects }),
  '/restart': async () => {
    const was = h.core.lifecycle.voice() === 'connected';
    await h.close();
    return { address: await start({ join: was }) };
  },
  '/lose': async () => { state.next = 'lose'; },
  '/break': async () => { state.next = 'break'; },
  '/hold-speech': async () => { state.holdSpeech = true; },
  '/finish-speech': async () => { state.holdSpeech = false; h.player.finish(); },
}));

const control = http.createServer(async (req, res) => {
  const effect = does.get(req.url);
  const known = typeof effect === 'function';
  const said = known ? await effect() : null;
  res.writeHead(known ? 200 : 404, { 'content-type': 'application/json' });
  res.end(JSON.stringify(said ?? {}));
});
control.listen(0, '127.0.0.1', async () => {
  const address = await start({ join: process.argv.includes('--joined') });
  process.stdout.write(`${JSON.stringify({
    address, control: `http://127.0.0.1:${control.address().port}`, server: GUILD, room: CHANNEL,
    credential: OWNER.credential, other: OTHER.credential, narrow: NARROW.credential,
  })}\n`);
});
