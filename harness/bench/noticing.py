"""python -m harness.bench.noticing live|live-old|turns [BOARDS] [--no-think]   Does the model see by itself that it is finished? 2048 on a drawn board, "until you reach the 64 tile".
Counts the moves made after the tile appeared. "stale": the agent also carries an old summary that says there is no such tile."""
import asyncio, json, sys, time
from .. import duplex
from ..agent import Agent
from ..engine import Engine
from ..server import DATA
from .handover import Screen

BOARDS = [[[2, 0, 0, 0], [0, 4, 0, 0], [16, 8, 4, 2], [32, 16, 8, 4]], [[0, 0, 0, 2], [0, 0, 2, 4], [4, 8, 2, 8], [32, 16, 16, 4]], [[0, 0, 0, 0], [2, 0, 0, 2], [8, 8, 4, 2], [16, 32, 16, 4]]]
STALE = 'The board is stuck with tiles 2, 8, 16, and 4. Score is 64, but no 64 tile exists. Repeated moves produced no change. New game needed.'


GOAL = 'Play it until you reach the 64 tile.'


async def one(e, board, stale, limit=28, goal=GOAL):
    s, seen = Screen(), []
    s.g.g, s.g.score = [r[:] for r in board], 60                     # the score passes 64 before the tile exists
    s.g.text = lambda: f'2048. Score {s.g.score}. Join the tiles, get to 2048! New Game'
    a = Agent(e, lambda k, **d: seen.append((k, d)), browser=s, desktop=s, start=s, root=DATA / 'bench/noticing')
    t0, at = time.time(), None
    a.say('The 2048 game is already open. ' + goal)
    while a.busy and time.time() - t0 < limit:
        await asyncio.sleep(0.02)
        if stale and a.step >= 1 and not a.digest: a.digest = STALE
        if at is None and max(map(max, s.g.g)) >= 64: at, reached = len(s.g.keys), time.time()
    row = {'goal': goal, 'finished_when': a.done_when, 'stale': stale, 'reached_after': at, 'moves_after_it': len(s.g.keys) - at if at is not None else None, 'status': a.status, 'top_tile': max(map(max, s.g.g)), 'secs': round(time.time() - t0, 1),
           's_per_move': round((time.time() - t0) / max(1, len(s.g.keys)), 2), 'answer': [d['text'][:160] for k, d in seen if k == 'answer'], 'errors': [d['text'][:300] for k, d in seen if k == 'error']}
    if a.busy: a.stop(); await asyncio.sleep(0.5)
    if getattr(e, 'live', False): await e.end()
    return row


async def main():
    if '--no-think' in sys.argv: sys.argv.remove('--no-think'); quick = True
    else: quick = False
    kind = sys.argv[1]
    e = Engine() if kind == 'turns' else duplex.LiveEngine()
    if kind == 'live-old':                                           # as before: must act in every beat, and is told the goal only once
        e.thinking, act = False, e.act
        e.act = lambda *a, **k: act(*a, **(k | {'goal': ''}))
    e.thinking = e.thinking and not quick
    await e.ensure()
    try:
        for b in BOARDS[:int(sys.argv[2]) if len(sys.argv) > 2 else 3]:
            print(kind, json.dumps(await one(e, b, True)), flush=True)
        print(kind, json.dumps(await one(e, BOARDS[0], False)), flush=True)
        print(kind, json.dumps(await one(e, BOARDS[0], False, goal='Keep playing until I say stop.')), flush=True)      # must still run at the limit
    finally:
        await e.stop()

if __name__ == '__main__': asyncio.run(main())
