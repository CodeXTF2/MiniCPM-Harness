"""Runs requests without the chat window and prints the chain: python -m harness.cli [options] "request" ..."""
import asyncio, json, sys, time
from .agent import Agent
from .browser import Browser
from .options import engine as make_engine, front, parser, rules
from .server import DATA


async def main():
    sys.stdout.reconfigure(encoding='utf-8')
    p = parser('python -m harness.cli', 'Runs requests one after another without the chat window and prints what happens.')
    p.add_argument('--limit', type=float, default=600, metavar='SECONDS', help='stop each request after this time (default 600)')
    p.add_argument('requests', nargs='+', metavar='request')
    a = p.parse_args()
    engine, limit, root = make_engine(p, a), a.limit, DATA / 'test'
    t0 = time.time()

    def emit(kind, **d):
        if kind in ('think', 'thinking', 'idle', 'status'): return
        if kind == 'plan': d = {'plan': '\n' + agent.plan_text()}
        print(f'{time.time() - t0:6.1f}s {kind}: ' + ' '.join(f'{v}' if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in d.values() if v is not None)[:700], flush=True)
        if kind in ('ask', 'confirm'): asyncio.get_running_loop().call_later(0.5, agent.say, 'no' if kind == 'confirm' else 'Please decide yourself and continue.')
    agent = Agent(engine, emit, browser=Browser(profile=root / 'profile', downloads=root / 'workspace' / 'downloads'), root=root, rules=rules(p, a))
    agent.place(front(p, a))
    for request in a.requests:
        print(f'\n>>> {request}'); agent.say(request)
        await asyncio.wait({agent.task}, timeout=limit)
        if agent.busy:
            print(f'--- limit reached, sending stop'); t = time.time(); agent.say('stop'); await asyncio.wait({agent.task}); print(f'--- stopped in {time.time() - t:.2f}s')
        print(f'=== {agent.status}, {agent.step} steps, {time.time() - t0:.0f}s, context {agent.engine.used}')
    await agent.close()

if __name__ == '__main__':
    asyncio.run(main())
