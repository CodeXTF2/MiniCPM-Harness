"""python -m harness.bench.steps URL SECONDS "REQUEST" [--no-think]   Where the time of a step goes, with the real agent in real windows.
URL: a running live server. Each moment of a step is counted once, for the innermost thing that was going on. {page} in the request: a folder of local test pages."""
import asyncio, statistics, sys, threading, time
from collections import defaultdict
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from .. import browser, desktop, duplex
from ..agent import Agent
from ..server import DATA

reads = []                                                           # (when, tokens that came in with a beat)
spans, steps = [], []                                                # (what, from, to, depth); (when it was decided, name, result)
depth = 0


def timed(cls, name, label):
    old = getattr(cls, name)
    async def run(self, *a, **kw):
        global depth
        depth += 1; d, t = depth, time.perf_counter()
        try:
            return await old(self, *a, **kw)
        finally:
            depth -= 1; spans.append((label(self, a, kw) if callable(label) else label, t, time.perf_counter(), d))
    setattr(cls, name, run)


def watch_model():
    old = duplex.Live.beat
    async def beat(self, *a, **kw):
        global depth
        depth += 1; d, t = depth, time.perf_counter(); part, was, first = 'model: read the screen', self.used, True
        def cut(now_part):
            nonlocal t, part
            n = time.perf_counter(); spans.append((part, t, n, d)); t, part = n, now_part
        try:
            async for m in old(self, *a, **kw):
                k = m['type']
                if first and self.used > was: first = False; reads.append((time.perf_counter(), self.used - was))
                if k == 'response.think.delta' and part != 'model: think': cut('model: think')
                elif k == 'response.tool_call.begin': cut('model: write the action')
                elif k == 'response.tool_call.done': cut('model: after the action')
                yield m
        finally:
            depth -= 1; cut('')
    duplex.Live.beat = beat


def report():
    """Every moment belongs to the deepest span that covers it."""
    total, rows = defaultdict(float), []
    for (a, name, _), (b, _, _) in zip(steps, steps[1:]):
        cuts, here = sorted({a, b, *(x for s in spans for x in s[1:3] if a < x < b)}), defaultdict(float)
        near = [s for s in spans if s[2] > a and s[1] < b]
        for x, y in zip(cuts, cuts[1:]):
            over = [s for s in near if s[1] <= x and s[2] >= y]
            here[max(over, key=lambda s: s[3])[0] if over else 'harness: python'] += y - x
        rows.append((name, b - a, here, sum(n for t, n in reads if a < t <= b)))
        for k, v in here.items(): total[k] += v
    n = max(1, len(rows))
    print(f'{len(rows)} steps, median {statistics.median(r[1] for r in rows):.2f} s, mean {sum(r[1] for r in rows) / n:.2f} s' if rows else 'no steps')
    for k, v in sorted(total.items(), key=lambda x: -x[1]): print(f'  {v / n * 1000:6.0f} ms  {100 * v / max(1e-9, sum(total.values())):4.1f}%  {k}')
    print('each step:')
    for name, s, here, n in rows: print(f'  {s:5.2f} s  {name:12} {n:5} tokens in and out | ' + ', '.join(f'{k.replace("model: ", "")} {v * 1000:.0f}' for k, v in sorted(here.items(), key=lambda x: -x[1])[:6]))


async def main(url, seconds, request):
    for cls, name, label in ((desktop.Desktop, 'raw', lambda s, a, k: f'helper: {a[0]}'), (desktop.Desktop, 'quiet', 'helper: python'), (desktop.Desktop, 'settle', 'wait: after the action'), (desktop.Desktop, 'look', 'look: python'),
                             (browser.Browser, 'send', lambda s, a, k: f'chrome: {a[0]}'), (browser.Browser, 'glance', 'wait: page reacts'), (browser.Browser, 'settle', 'wait: after the action'), (browser.Browser, 'look', 'look: python'), (browser.Browser, 'shot', 'look: shrink the picture'),
                             (duplex.Live, 'send', 'harness: send')):
        timed(cls, name, label)
    watch_model()
    srv = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(Path(__file__).parent.parent / 'tests/pages')))
    srv.RequestHandlerClass.log_message = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    e, log = duplex.LiveEngine(url, 'bench'), []
    def emit(k, **d):
        if k == 'action': steps.append((time.perf_counter(), d['name'], ''))
        if k in ('answer', 'error', 'result', 'ask'): log.append(f'{k}: {d["text"][:150]}')
    a = Agent(e, emit, root=DATA / 'bench/steps')
    await e.ensure(); e.thinking = '--no-think' not in sys.argv
    a.say(request.replace('{page}', f'http://127.0.0.1:{srv.server_port}')); t0 = time.time()
    while a.busy and time.time() - t0 < float(seconds): await asyncio.sleep(0.05)
    print('status', a.status if not a.busy else 'stopped by the time limit'); report(); print('\n'.join(log[-40:]))
    a.stop(); await asyncio.sleep(0.3); await a.close(); srv.shutdown()

if __name__ == '__main__': asyncio.run(main(*[x for x in sys.argv[1:] if not x.startswith('--')]))
