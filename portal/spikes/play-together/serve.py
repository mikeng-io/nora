"""A test of playing together: one clock, one schedule, and what each device's speaker was heard to be late by. Private network only."""
import asyncio, json, math, struct, sys, time, wave
from pathlib import Path
from aiohttp import web, WSMsgType
HERE, PORT = Path(__file__).parent, int(sys.argv[1]); M = HERE / 'media'; M.mkdir(exist_ok=True); R = 44100
T0 = time.monotonic(); ms = lambda: (time.monotonic() - T0) * 1000
def say(*a): print(f'{ms()/1000:8.1f}s', *a, flush=True)
def wav(name, seconds, marks):
    data = bytearray(int(seconds * R) * 2)
    for at, samples in marks:
        i = int(round(at * R)) * 2; data[i:i + len(samples)] = samples
    with wave.open(str(M / name), 'wb') as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(R); w.writeframes(bytes(data))
pack = lambda f, n: b''.join(struct.pack('<h', int(30000 * f(i / R, i / n))) for i in range(n))
LOW, HIGH, LONG, SLOTS, GAP, ROUNDS = 1800, 6800, .06, 6, .7, 5
chirp = pack(lambda t, u: .8 * math.sin(2 * math.pi * (LOW * t + (HIGH - LOW) * t * t / (2 * LONG))) * math.sin(math.pi * u) ** .5, int(LONG * R))
for s in range(SLOTS): wav(f'tones-{s}.wav', 1 + SLOTS * GAP * ROUNDS + 3, [(1 + r * SLOTS * GAP + s * GAP, chirp) for r in range(ROUNDS)])
tick = lambda hz: pack(lambda t, u: .7 * math.sin(2 * math.pi * hz * t) * math.exp(-t * 90), int(.05 * R))
wav('clicks.wav', 120, [(i * .5, tick(1800 if i % 4 == 0 else 1100)) for i in range(240)]); wav('quiet.wav', .5, [])
if (HERE / 'song.m4a').exists(): (M / 'song.m4a').write_bytes((HERE / 'song.m4a').read_bytes())
devices, socks, play, last, listener = {}, {}, None, [0.0], None
async def tell():
    m = json.dumps({'t': 'state', 'play': play, 'listener': listener, 'devices': list(devices.values())})
    for w in list(socks.values()):
        try: await w.send_str(m)
        except Exception: pass
async def ws(request):
    global play, listener
    w = web.WebSocketResponse(heartbeat=20); await w.prepare(request); me = None
    async for raw in w:
        if raw.type != WSMsgType.TEXT: continue
        got = ms(); m = json.loads(raw.data); t = m['t']
        if t == 'ping': await w.send_str(json.dumps({'t': 'pong', 'c': m['c'], 's': got})); continue
        if t == 'hello':
            me = m['me']; socks[me] = w; devices.setdefault(me, {'id': me, 'kind': m['kind'], 'slot': None, 'joined': False, 'late': 0, 'measured': False, 'at': None}); say('hello', me, m['kind'])
        d = devices[me]
        if t == 'join':
            used = {x['slot'] for x in devices.values() if x['joined'] and x is not d}
            if d['slot'] is None or d['slot'] in used: d['slot'] = next((s for s in range(SLOTS) if s not in used), 0)
            d['joined'] = True; say('join', me, d['kind'], 'slot', d['slot'])
        if t == 'listen':
            if m['on'] and listener is None: listener = me
            if not m['on'] and listener == me: listener = None
            say('listener is', listener)
        if t == 'play' and listener not in (None, me): say('ignored', m['what'], 'by', me)
        elif t == 'play': play = {'what': m['what'], 'start': ms() + (1500 if m['what'] == 'tones' else 450)}; say('play', m['what'], 'by', me)
        if t == 'stop' and listener in (None, me): play = None; say('stop by', me)
        if t == 'at':
            d['at'] = {k: m[k] for k in ('err', 'rate', 'seeks', 'settled', 'rtt', 'hidden', 'paused')}; say('at', me, d['kind'], d['at'])
        if t == 'note': say('note', me, d['kind'], m['what'], m.get('state'))
        if t == 'oops': say('OOPS', me, m['what'])
        if t == 'heard':
            say('heard by', me, d['kind'], 'pass', m['pass'], json.dumps(m['found']), 'of', m['slots'], f"loud {m['loud']:.7f}", m['rate'], m['input'])
            f = {int(k): v['ms'] for k, v in m['found'].items()}
            if len(f) > 1:
                ref = min(f.values())
                for x in devices.values():
                    if x['joined'] and x['slot'] in f: x['late'] += f[x['slot']] - ref; x['measured'] = True
                low = min(x['late'] for x in devices.values() if x['measured'])
                for x in devices.values():
                    if x['measured']: x['late'] -= low
        # Once a second from every phone: told to everybody at most once a second, so a press never waits behind it.
        if t == 'at':
            if got - last[0] < 1000: continue
            last[0] = got
        await tell()
    if me and socks.get(me) is w: socks.pop(me); devices.pop(me, None); say('gone', me); listener = None if listener == me else listener; await tell()
    return w
async def page(_): return web.FileResponse(HERE / 'page.html', headers={'Cache-Control': 'no-store'})
async def js(_): return web.FileResponse(HERE / 'align.js', headers={'Content-Type': 'text/javascript', 'Cache-Control': 'no-store'})
app = web.Application(); app.router.add_get('/', page); app.router.add_get('/align.js', js); app.router.add_get('/ws', ws); app.router.add_static('/media', M)
web.run_app(app, host='127.0.0.1', port=PORT, print=None)
