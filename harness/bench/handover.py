"""python -m harness.bench.handover   The real agent loop in live mode on a drawn game: several summaries and session handovers, an order in the middle, an exact end."""
import asyncio, base64, io, json, shutil, time
from PIL import Image
from .. import duplex
from ..agent import Agent
from ..browser import ToolError
from ..server import DATA
from .worlds import Game


class Screen:
    kind, dialog, quick, is_open, pid = 'browser', None, True, True, None
    async def windows(self): return []
    def __init__(self): self.g = Game(3)
    async def start(self): pass
    async def close(self): pass
    async def rest(self): pass
    async def pause(self, n): await asyncio.sleep(0.3)
    def __getattr__(self, name):                                     # what this screen cannot do is refused, like by a real one
        if name not in ('click', 'click_at', 'type', 'drag', 'scroll', 'read', 'find', 'answer_dialog', 'open_url', 'search', 'back', 'tab', 'choose'): raise AttributeError(name)
        async def refuse(*a, **kw): raise ToolError('this does not work here: it is a game for the arrow keys')
        return refuse
    def take_events(self): return []
    async def look(self):
        b = self.g.picture(); im = Image.open(io.BytesIO(base64.b64decode(b))).convert('L').resize((64, 40))
        return {'head': 'BROWSER: "2048" http://game/', 'text': self.g.text(), 'url': 'http://game/', 'visual': True, 'b64': b, 'thumb': im}
    async def press(self, keys):
        dead = [k for k in keys if 'othing' in self.g.do('press_key', {'key': k})]
        return 'pressed ' + ', '.join(keys), dead


async def main():
    root = DATA / 'bench/handover'
    s, e, seen = Screen(), duplex.LiveEngine(args=['--context', '24576']), []            # summarises above 8192 tokens, to get several in a minute
    a = Agent(e, lambda k, **d: seen.append((k, d)), browser=s, desktop=s, start=s, root=root)
    await e.ensure(); t0, at, peak = time.time(), None, 0
    a.say('The 2048 game is already open. Make exactly 40 moves that change the board, then stop.')
    while a.busy and time.time() - t0 < 85:
        await asyncio.sleep(0.05); peak = max(peak, e.used)
        if at is None and s.g.moves >= 20: at = len(s.g.keys); told = time.time(); a.say('From now on only use left and down, unless neither of them moves anything.')
    k = s.g.keys[at:] if at else []
    print(json.dumps({'status': a.status, 'moves': s.g.moves, 'wasted': s.g.wasted, 'score': s.g.score, 'secs': round(time.time() - t0, 1), 'summaries': sum(d.get('text') == 'summarising earlier steps' for x, d in seen if x == 'status'), 'sessions': e.opened, 'peak_tokens': peak, 'beats': e.beats,
                      'after_order': ' '.join(k), 'errors': [d for x, d in seen if x == 'error']}))
    print('last summary:', a.digest)
    print('answer:', [d for x, d in seen if x == 'answer'])
    if a.busy: a.stop(); await asyncio.sleep(1)
    await a.close()

if __name__ == '__main__': asyncio.run(main())
