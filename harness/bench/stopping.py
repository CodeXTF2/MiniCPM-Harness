"""python -m harness.bench.stopping [rounds]   Does the live mode stop when the whole task is done, not before and not after?"""
import asyncio, json, sys, time
from ..duplex import Live, ask
from ..server import DATA, Server
from .compare import LAG, SYSTEM
from .worlds import Game, Score60, TenMoves, Tickets

CHECK = {'type': 'object', 'properties': {'missing': {'type': 'string', 'description': 'what is still missing, empty if nothing'}, 'complete': {'type': 'boolean'}}, 'required': ['missing', 'complete']}

REMIND = '\nCompare this with the TASK. If all of it is finished now, call done. If not, do the next action.'


async def run(e, w, policy, secs):
    s, t0, beats, refused, log, idle = Live(e), time.time(), 0, 0, [], 0
    await s.open(SYSTEM + w.goal + '\n', w.tools); await s.say('Start now. Screen: ' + w.text())
    while time.time() - t0 < secs:
        need = {'free': 0, 'act': 2, 'remind': 2}[policy]
        beats += 1; calls = []
        async for m in s.beat(w.picture(), need):
            if m['type'] == 'response.tool_call.done': calls.append(m)
        assert len(calls) <= 1, 'the one-action switch is not active'
        idle += not calls
        for m in calls:
            c = m.get('call') or {}
            if c.get('name') == 'done':
                claim = json.dumps(c.get('arguments')); t = time.time(); await s.close(); await asyncio.sleep(.3)
                v = await ask(e, f'Check strictly whether a task is finished. Judge from the evidence, not from the claim.\nTask: {w.goal}\nLast actions:\n' + '\n'.join(log[-12:]) + f'\nCurrent screen: {w.text()}\nClaim of the agent: {claim}', CHECK, w.picture())
                took = round(time.time() - t, 1)
                if v and v.get('complete') in (True, 'true'):
                    w.done = True; w.answer = str((c.get('arguments') or {}).get('code'))
                    return {**w.report(), 'secs': round(time.time() - t0, 1), 'beats': beats, 'idle': idle, 'refused': refused, 'check_s': took}
                refused += 1; await asyncio.sleep(.3); s = Live(e)
                await s.open(SYSTEM + w.goal + '\n', w.tools)
                await s.say('Work so far:\n' + '\n'.join(log[-12:]) + f'\nThe task is NOT finished: {(v or {}).get("missing")}. Carry on. Screen: ' + w.text())
                break
            r = w.do(c.get('name'), c.get('arguments') or {}); log.append(f'- {c.get("name")} {json.dumps(c.get("arguments"))} -> {r}')
            await asyncio.sleep(LAG); await s.result(m['tool_call_id'], r + ' Screen: ' + w.text() + (REMIND if policy == 'remind' else ''))
    await s.close(); await asyncio.sleep(.3)
    return {**w.report(), 'secs': round(time.time() - t0, 1), 'beats': beats, 'idle': idle, 'refused': refused, 'TIMEOUT': True}


async def main():
    e = Server('live'); await e.ensure()
    try:
        for policy in sys.argv[2].split(',') if len(sys.argv) > 2 else ('act', 'adaptive'):
            for W in (TenMoves, Score60, Tickets):
                for seed in range(int(sys.argv[1]) if len(sys.argv) > 1 else 3):
                    try: r = await run(e, W(seed + 1), policy, 22)
                    except Exception as x: r = {'FAILED': repr(x)[:250]}; await asyncio.sleep(1)
                    r = {'policy': policy, 'task': W.__name__, **r}; print(json.dumps(r), flush=True)
                    with open(DATA / 'bench/stopping.jsonl', 'a') as f: f.write(json.dumps(r) + '\n')
    finally:
        await e.stop()

if __name__ == '__main__': asyncio.run(main())
