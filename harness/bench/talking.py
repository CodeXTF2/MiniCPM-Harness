"""python -m harness.bench.talking URL SECONDS FILE.wav@SECOND ...   Speech during a task: the real agent loop on a drawn 2048 game, with recorded
speech (16 kHz, mono, 16 bit) in the place of the microphone. Shows what the agent does about each sentence, and when."""
import array, asyncio, json, math, random, sys, time, wave
from pathlib import Path
from .. import duplex, voice
from ..agent import Agent
from ..server import DATA
from .handover import Screen


class Recorded(voice.Mic):
    """Runs in real time: a little noise, and the recordings when they are due."""
    name = 'recorded'
    def __init__(self, clips):
        self.reset()
        self.said = []
        self.due = [(at, name, self.load(name)) for name, at in clips]
        self.t0, self.r, self.task = time.monotonic(), random.Random(1), asyncio.create_task(self.run())

    def load(self, name):
        with wave.open(name) as w:
            assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
            return [x / 32768 for x in array.array('h', w.readframes(w.getnframes()))]

    async def run(self):
        n, queue = 0, []
        while not self.closed:
            while n * voice.BLOCK / voice.RATE < time.monotonic() - self.t0:
                for d in [d for d in self.due if d[0] <= n * voice.BLOCK / voice.RATE]:
                    self.due.remove(d); queue += d[2]; self.said.append((time.time(), time.time() + len(d[2]) / voice.RATE, Path(d[1]).stem))
                part, queue = queue[:voice.BLOCK], queue[voice.BLOCK:]
                part += [0.0] * (voice.BLOCK - len(part))
                self._take(array.array('f', [x + self.r.gauss(0, 0.0008) for x in part]).tobytes(), voice.BLOCK, None, None); n += 1
            await asyncio.sleep(0.01)

    def close(self): self.closed = True


async def main(url, seconds, *clips):
    s, e, log = Screen(), duplex.LiveEngine(url, 'bench'), []
    a = Agent(e, lambda k, **d: log.append((time.time(), k, d)), browser=s, desktop=s, start=s, root=DATA / 'bench/talking')
    await e.ensure()
    e.thinking, e.burst = '--no-think' not in sys.argv, 1
    a.say('The 2048 game is already open. Play it and keep making moves until I say stop.')
    while not a.step and a.busy: await asyncio.sleep(0.05)
    t0 = time.time(); e.mic = m = Recorded([(c.rsplit('@', 1)[0], float(c.rsplit('@', 1)[1])) for c in clips])
    while a.busy and time.time() - t0 < float(seconds): await asyncio.sleep(0.05)
    events = [(t, 'SPEECH', f'{n}, until {end - t0:.1f}') for t, end, n in m.said]
    for t, k, d in log:
        if k == 'plan': events.append((t, 'PLAN', ''))
        if k == 'action': events.append((t, 'press' if d['name'] == 'press_keys' else d['name'], ' '.join(map(str, d['args'].get('keys', []))) if d['name'] == 'press_keys' else json.dumps(d['args'], ensure_ascii=False)[:400]))
        elif k in ('said', 'answer', 'error', 'stopped', 'ask', 'rethink', 'reply'): events.append((t, k.upper(), str(d.get('text', ''))[:300]))
    line = ''
    for t, k, d in sorted(events):
        if k == 'press': line += f' {d}'; continue
        if line: print('        ', line.strip()); line = ''
        print(f'{t - t0:7.1f}  {k}  {d}')
    print('        ', line.strip())
    print(json.dumps({'status': a.status, 'secs': round(time.time() - t0, 1), 'steps': a.step, 's_per_step': round((time.time() - t0) / max(1, a.step), 2), 'finished_when': a.done_when, 'plan': [p['text'] for p in a.plan], 'extra': a.extra}, ensure_ascii=False))
    a.stop(); await asyncio.sleep(0.5); m.close()
    await a.close()

if __name__ == '__main__': asyncio.run(main(*[x for x in sys.argv[1:] if not x.startswith('--')]))
