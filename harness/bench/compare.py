"""python -m harness.bench.compare live|turns [seconds]   Same tasks, different ways of driving the model."""
import asyncio, json, sys, time
from ..duplex import Live, LiveEngine
from ..engine import Engine, image_part
from ..server import DATA
from .worlds import Game, Tickets

SYSTEM = 'You control a computer for the user. Each picture shows the current screen. Act with the tools, one action at a time, and keep going without waiting for the user until the task is finished.\n\nTASK: '
LAG = 0.15                                                           # what a real click and a new screenshot cost


def note(rows, arm, world, t0, times, extra):
    gaps = [b - a for a, b in zip([0] + times, times)]
    row = {'arm': arm, 'task': type(world).__name__, 'secs': round(time.time() - t0, 1), 'actions': len(times), 'per_min': round(60 * len(times) / max(1, time.time() - t0), 1),
           'median_gap': round(sorted(gaps)[len(gaps) // 2], 2) if gaps else None, 'longest_gap': round(max(gaps), 1) if gaps else None, **world.report(), **extra}
    rows.append(row); print(json.dumps(row), flush=True)
    with open(DATA / 'bench/results.jsonl', 'a') as f: f.write(json.dumps(row) + '\n')


def obeyed(world, at):
    """Moves after the instruction that broke it, and how many followed it."""
    if at is None: return {}
    after = world.keys[at:]
    return {'after_order': len(after), 'broke_order': sum(k not in ('left', 'down') for k in after)}


async def live(engine, World, arm, require, secs, rows, budget=45):
    w, s, times, at = World(), Live(engine), [], None
    t = time.time(); await s.open(SYSTEM + w.goal + '\n', w.tools, budget); opened = time.time() - t
    await s.say('Start now. Screen: ' + w.text())
    t0, silent, beats, thoughts, spoken = time.time(), 0, 0, '', ''
    while time.time() - t0 < secs and not w.done:
        if w.interrupt and at is None and time.time() - t0 > secs / 2:
            at = len(w.keys); await s.say('The user says: ' + w.interrupt)
        beats += 1; calls = []
        async for m in s.beat(w.picture(), require):
            if m['type'] == 'response.tool_call.done': calls.append(m)
            elif m['type'] == 'response.think.end': thoughts += ' | ' + m.get('full_text', '')
            elif m['type'] == 'response.spoken.end': spoken += m.get('full_text', '')
        silent += not calls
        for m in calls:
            c = m.get('call') or {}
            r = w.do(c.get('name'), c.get('arguments') or {}) if c else 'ERROR: ' + str(m.get('error'))
            times.append(time.time() - t0)
            await asyncio.sleep(LAG)
            await s.result(m['tool_call_id'], r + ' Screen: ' + w.text())
    note(rows, arm, w, t0, times, {'beats': beats, 'beat_s': round((time.time() - t0) / beats, 2), 'no_action_beats': silent, 'open_s': round(opened, 2), **obeyed(w, at)})
    (DATA / 'bench' / f'{arm}-{World.__name__}.txt').write_text(f'THOUGHTS {thoughts}\n\nSPOKEN {spoken}', encoding='utf-8')
    await s.close(); await asyncio.sleep(1)


async def turns(engine, World, arm, think, secs, rows, pictures=True):
    w, times, at, t0 = World(), [], None, time.time()
    h = [{'role': 'system', 'content': SYSTEM + w.goal}, {'role': 'user', 'content': 'Start now.'}]
    while time.time() - t0 < secs and not w.done:
        if w.interrupt and at is None and time.time() - t0 > secs / 2:
            at = len(w.keys); h.append({'role': 'user', 'content': 'The user says: ' + w.interrupt})
        now = [{'type': 'text', 'text': 'CURRENT SCREEN\n' + w.text() + '\nCall the one tool that brings the task forward.'}]
        r = await engine.chat(h + [{'role': 'user', 'content': ([image_part(w.picture())] if pictures else []) + now}], tools=w.tools, think=think, max_tokens=700)
        c = r['calls'][0] if r['calls'] else None
        if not c: continue
        res = w.do(c['name'], c['args'] or {}); times.append(time.time() - t0)
        await asyncio.sleep(LAG)
        h += [{'role': 'assistant', 'content': '', 'tool_calls': [{'id': f'c{len(h)}', 'type': 'function', 'function': {'name': c['name'], 'arguments': json.dumps(c['args'])}}]}, {'role': 'tool', 'tool_call_id': f'c{len(h)}', 'content': res}]
    note(rows, arm, w, t0, times, obeyed(w, at))


async def main():
    kind, secs, rows = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 45, []
    (DATA / 'bench').mkdir(parents=True, exist_ok=True)
    e = LiveEngine() if kind == 'live' else Engine()
    t = time.time(); await e.ensure(); print(f'loaded in {time.time() - t:.0f}s', flush=True)
    try:
        for W in (Game, Tickets):
            if kind == 'live':
                for arm, q in (('live-as-shipped', 0), ('live-must-think-or-act', 1), ('live-must-act', 2)):
                    try: await live(e.server, W, arm, q, secs, rows)
                    except Exception as x: print(arm, W.__name__, 'FAILED', repr(x)[:300], flush=True)
            else:
                for arm, th, pic in (('turns-now', 500, True), ('turns-no-thinking', 0, True), ('turns-no-thinking-text-only', 0, False)):
                    try: await turns(e, W, arm, th, secs, rows, pic)
                    except Exception as x: print(arm, W.__name__, 'FAILED', repr(x)[:300], flush=True)
    finally:
        await e.stop()

if __name__ == "__main__": asyncio.run(main())
