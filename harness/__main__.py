"""python -m harness          the agent in the terminal; --help lists the options
python -m harness --fake   the same window with a scripted agent: no model, no browser, no real actions"""
import asyncio, ctypes, sys, tempfile
from types import SimpleNamespace
from .agent import Agent
from . import options
from .tui import Tui, set_title


class FakeEngine:
    thinking = True

    def __init__(self, pace):
        self.pace, self.last, self.used, self.ready = pace, {}, 0, False

    async def ensure(self, status=lambda s: None):
        for i in range(0 if self.ready else 6):
            status(f'loading the model {i}s')
            await asyncio.sleep(0.5 * self.pace)
        self.ready = True

    async def stop(self):
        self.ready = False


SCRIPT = [  # (thought, tool, arguments, result, ok)
    ('I need the opening hours first. The official site of the museum is the best source, so I will search for it.', 'search_web', {'query': 'science museum london opening hours', 'why': 'find the official page'}, 'results for "science museum london opening hours"', True),
    ('The first result is the official site. There is also a cookie banner on the page. I will open the result [12] and deal with the banner if it is still there.', 'click', {'id': 12, 'why': 'open the official page'}, 'clicked link "Visit us | Science Museum". Now on "Visit us | Science Museum" https://www.sciencemuseum.org.uk/visit', True),
    ('A cookie banner covers the page. Escape often closes these.', 'press_keys', {'keys': ['escape'], 'why': 'close the cookie banner'}, 'ERROR: the page did not react to the key', False),
    ('That did nothing. There is a button for it, [3].', 'click', {'id': 3, 'why': 'accept only the needed cookies'}, 'clicked button "Only necessary"', True),
    ('The hours should be further down. read_page is faster than scrolling.', 'read_page', {'find': 'opening hours last entry', 'why': 'get the exact times'}, 'Parts of the page about "opening hours last entry":\nOpening times\nOpen daily, 10.00-18.00\nLast entry 17.15\nClosed 24-26 December\nSchool holidays: open until 19.00 on some days\nGalleries begin to close 30 minutes before the museum closes\nAdmission is free. Booking a ticket is recommended', True),
    ('I have the times. They must be saved before I leave the page.', 'note', {'text': 'Science Museum: daily 10.00-18.00, last entry 17.15, closed 24-26 December, free', 'why': 'needed for the file'}, 'saved', True),
    ('Step 1 is finished.', 'step_done', {'step': 1, 'result': 'daily 10.00-18.00, last entry 17.15', 'why': 'the times are noted'}, 'step 1 done. Next: Check the ticket price', True),
    ('Now the ticket. The button "Book now" shows the price in the next step, but it could commit the user to something.', 'click', {'id': 27, 'why': 'see the ticket price'}, 'clicked button "Book now"', True),
    ('The ticket is free. Now I can write the file.', 'step_done', {'step': 2, 'result': 'entry is free', 'why': 'the price is known'}, 'step 2 done. Next: Save the facts to a file', True),
    ('', 'write_file', {'name': 'museum.md', 'text': '# Science Museum\n...', 'why': 'the file the user asked for'}, 'saved museum.md (212 bytes)', True),
    ('The file is written.', 'step_done', {'step': 3, 'result': 'museum.md', 'why': 'file saved'}, 'step 3 done. All steps are done. Check the result and call done.', True),
]
ANSWER = """The **Science Museum** in London is open every day.

| | |
|---|---|
| Hours | 10.00 to 18.00 |
| Last entry | 17.15 |
| Closed | 24 to 26 December |
| Price | free, booking recommended |

I saved this in `museum.md`."""


class FakeAgent(Agent):
    """The real Agent with a script in the place of the model and the tools."""
    def __init__(self, root, pace=1.0):
        page = SimpleNamespace(kind='browser', open_url=self.nothing, close=self.nothing)
        app = SimpleNamespace(kind='desktop', real=False, close=self.nothing)
        super().__init__(FakeEngine(pace), browser=page, desktop=app, root=root)
        self.pace = pace

    async def nothing(self, *a):
        await asyncio.sleep(0)

    async def run(self, text=None):
        start = min(self.step, len(SCRIPT) - 1) if text is None else 0
        if text is not None:
            self.reset(text)
            self.emit('status', text='planning')
            await asyncio.sleep(1.5 * self.pace)
            self.plan = [{'text': s, 'done': False} for s in ('Find the opening hours on the official site', 'Check the ticket price', 'Save the facts to a file')]
        self.status = 'running'
        self.save()
        self.emit('plan')
        for thought, name, args, result, ok in SCRIPT[start:]:
            while self.inbox:
                self.extra.append(self.inbox.pop(0))
            self.emit('thinking')
            for word in thought.split(' '):
                self.emit('think', text=word + ' ')
                await asyncio.sleep(0.04 * self.pace)
            self.emit('thought', text=thought)
            self.step += 1
            self.engine.used += 1900
            self.engine.last = {'predicted_per_second': 96.4}
            self.emit('action', name=name, args=args, step=self.step)
            await asyncio.sleep(0.6 * self.pace)
            if args.get('id') == 27:
                said = await self.ask('This spends money or commits you to something, and you did not ask for it directly: button "Book now"\nAllow it? (yes / no)', 'confirm')
                ok = said.strip().lower().startswith('y')
                result = result if ok else f'ERROR: the user did not allow this and said: "{said}"'
            if name == 'note':
                self.emit('note', text=args['text'])
            if name == 'step_done':
                self.plan[args['step'] - 1]['done'] = True
                self.emit('plan')
            if name == 'write_file':
                self.workspace_file(args['name']).write_text(ANSWER, encoding='utf-8')
            self.emit('result', text=result, ok=ok)
            self.save()
        self.end({'result': ANSWER})


async def run(agent):
    app = Tui(agent, own_title=True)
    old = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetConsoleTitleW(old, 1024)
    set_title()
    try:
        await app.run_async()
    finally:
        print('Closing...')
        try:
            await app.close_agent()
        finally:
            set_title(old.value)


def main():
    p = options.parser('agent.ps1', 'A chat in the terminal with an agent that works in windows behind yours.')
    p.add_argument('--fake', action='store_true', help='show the window with a scripted agent (no model)')
    a = p.parse_args()
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit('This needs a terminal window. For a single request without one: python -m harness.cli "request"')
    if a.fake:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            agent = FakeAgent(root)
            agent.engine.thinking = not a.no_think
            asyncio.run(run(agent))
    else:
        asyncio.run(start(options.engine(p, a), options.rules(p, a), options.front(p, a)))


async def start(engine, rules, front):
    agent = Agent(engine, rules=rules)
    agent.place(front)
    await run(agent)


if __name__ == '__main__':
    main()
