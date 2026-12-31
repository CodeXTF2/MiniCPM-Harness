"""How fast the model answers the agent's own requests.
python -m harness.bench.speed record            runs the agent once on local pages and keeps its requests
python -m harness.bench.speed NAME [ENV=1 ...] [--server-option ...]   replays 8 of them with these settings, about 40 s"""
import asyncio, functools, json, os, re, subprocess, sys, threading, time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from ..agent import Agent
from ..browser import Browser
from ..engine import Engine
from ..server import DATA

FILE = DATA / 'bench/requests.jsonl'
TASKS = ('Open {url}form.html and fill in the order form: full name Ann Lee, email ann@example.com, comment "Please deliver in the morning", size Large, country Singapore. Then send the order and tell me what the page says.',
         'Open {url}slide.html and press the arrow keys right, down, left, up, right, down, left, up, one key per step. Then stop.')


async def record():
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    srv = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=str(Path(__file__).parent.parent / 'tests/pages')))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    e, bodies = Engine(), []
    real = e.http.stream
    def stream(*a, json=None, **k): bodies.append(json); return real(*a, json=json, **k)
    e.http.stream = stream
    root = DATA / 'test'
    agent = Agent(e, lambda kind, **d: kind in ('action', 'result', 'answer') and print(kind, str(d)[:150], flush=True), browser=Browser(profile=root / 'profile', downloads=root / 'workspace/downloads'), root=root)
    for t in TASKS:
        agent.say(t.format(url=f'http://127.0.0.1:{srv.server_port}/')); await asyncio.wait({agent.task}, timeout=100)
        if agent.busy: agent.say('stop'); await asyncio.wait({agent.task})
        print('===', agent.status, agent.step, 'steps', len(bodies), 'requests', flush=True)
    await agent.close(); FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text('\n'.join(json.dumps(b) for b in bodies), encoding='utf-8')


def gpu():
    """GB of graphics memory of the engine: on the card, and pushed out to normal RAM (slow)."""
    pid = subprocess.run(['powershell', '-NoProfile', '-Command', '(Get-Process llama-agent-server | Select-Object -First 1).Id'], capture_output=True, text=True).stdout.strip()
    q = f"$c=(Get-Counter '\\GPU Process Memory(pid_{pid}_*)\\Dedicated Usage','\\GPU Process Memory(pid_{pid}_*)\\Shared Usage').CounterSamples; $c | % {{ $_.Path.Split('\\')[-1] + '=' + $_.CookedValue }}"
    r = subprocess.run(['powershell', '-NoProfile', '-Command', q], capture_output=True, text=True).stdout
    return [round(sum(float(x.split('=')[1]) for x in r.split('\n') if x.startswith(k)) / 2**30, 2) for k in ('dedicated', 'shared')]


async def replay(name, opts, n=int(os.environ.get("BENCH_N", 8))):
    e = Engine(args=[o for o in opts if '=' not in o or o.startswith('-')], env=dict(o.split('=', 1) for o in opts if '=' in o and not o.startswith('-')))
    t = time.time(); await e.ensure(); load = time.time() - t; rows, answers = [], []
    try:
        for i, line in enumerate(FILE.read_text(encoding='utf-8').splitlines()[int(os.environ.get('BENCH_FROM', 0)):][:n]):
            b = json.loads(line) | {'temperature': 0, 'seed': 1}
            t = time.time(); r = await e.http.post(e.server.url + '/v1/chat/completions', json=b | {'stream': False, 'stream_options': None}, headers=e.server.headers)
            d = r.json()
            if 'choices' not in d: print(i, str(d)[:300]); answers.append(None); continue
            m = d['choices'][0]['message']; answers.append([m.get('reasoning_content'), m.get('content'), [c['function'] for c in m.get('tool_calls') or []]]); rows.append((time.time() - t, d['timings']))
        card = await asyncio.to_thread(gpu)
    finally:
        await e.stop()
    s = lambda k: sum(r[1].get(k, 0) for r in rows)
    out = {'name': name, 'opts': opts, 'requests': len(rows), 'total_s': round(sum(r[0] for r in rows), 1), 'read_s': round(s('prompt_ms') / 1000, 1), 'read_tokens': s('prompt_n'), 'write_s': round(s('predicted_ms') / 1000, 1),
           'write_tokens': s('predicted_n'), 'write_tps': round(1000 * s('predicted_n') / max(1, s('predicted_ms')), 1), 'guessed': s('draft_n'), 'right': s('draft_n_accepted'), 'card_gb': card[0], 'spilled_gb': card[1]}
    old = DATA / 'bench/answers-base.json'
    if name == 'base': old.write_text(json.dumps(answers))
    elif old.exists():
        base = json.loads(old.read_text()); act = lambda a: a and a[2]
        out['same_text'] = sum(a == b for a, b in zip(answers, base)); out['same_action'] = sum(act(a) == act(b) for a, b in zip(answers, base))
        (DATA / f'bench/answers-{re.sub(r"[^a-z0-9]+", "-", name.lower())}.json').write_text(json.dumps(answers))
    print(json.dumps(out), flush=True)
    with open(DATA / 'bench/speed.jsonl', 'a') as f: f.write(json.dumps(out) + '\n')


if __name__ == '__main__':
    asyncio.run(record() if sys.argv[1] == 'record' else replay(sys.argv[1], sys.argv[2:]))
