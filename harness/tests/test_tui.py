"""The chat window with a fake agent: no model, no browser, no windows. Run: .venv\\Scripts\\python.exe -m pytest harness/tests/test_tui.py"""
import asyncio, json
from contextlib import asynccontextmanager
import pytest
from textual.widgets import Markdown
from harness import tui
from harness.__main__ import FakeAgent
from harness.agent import TOOLS
from harness.tui import Action, Line, Thought, Tui, clean, describe

pytestmark = pytest.mark.asyncio
EVIL = '[red]x[/red] [link=http://a]b[/] \x1b[31mred\x1b[0m \x1b]0;title\x07end \x9b1m\u202e\ud800'


class Waiting(FakeAgent):
    """Does nothing by itself; the test sends the events."""
    def __init__(self, root):
        super().__init__(root, 0)
        self.heard, self.closed = [], False

    def say(self, text):
        self.heard.append(text)
        super().say(text)

    async def run(self, text=None):
        if text is not None:
            self.reset(text)
        self.status = 'running'
        self.step += 1
        await asyncio.Event().wait()

    async def close(self):
        self.closed = True
        await super().close()


@asynccontextmanager
async def window(agent, size=(100, 32), loaded=True):
    app = Tui(agent)
    try:
        async with app.run_test(size=size) as pilot:
            if loaded:
                await until(pilot, lambda: not app.holding)
            yield app, pilot
    finally:
        await app.close_agent()


async def until(pilot, check):
    async with asyncio.timeout(20):
        while not check():
            await pilot.pause(0.02)
    await pilot.pause(0.15)


async def send(app, pilot, text):
    app.prompt.text = text
    await pilot.press('enter')
    await pilot.pause(0.15)


def shown(app):
    """What the chat says, as text."""
    return '\n'.join(w.source if isinstance(w, Markdown) else '\n'.join(l.plain for l in w.build(w.wide or 80)) for w in app.items)


def screen(app):
    return '\n'.join(''.join(s.text for s in strip) for strip in app.screen._compositor.render_strips())


async def test_thought_streams_and_collapses(tmp_path):
    async with window(Waiting(tmp_path)) as (app, pilot):
        app.emit('thinking')
        for word in 'The page shows a list. I will open the first one, then read on.'.split():
            app.emit('think', text=word + ' ')
        await pilot.pause(0.2)
        assert 'Thinking…' in shown(app) and 'read on.' in screen(app) and app.state == 'Thinking'
        app.emit('thought', text='The page shows a list.\nI will open the first one.')
        await pilot.pause(0.2)
        w = app.items[-1]
        assert len(w.build(80)) == 1 and w.build(80)[0].plain.startswith('✻ Thought for 0.') and 'The page shows a list. I will' in w.build(80)[0].plain
        assert w.size.height == 1
        await pilot.press('ctrl+t')
        await pilot.pause(0.1)
        assert w.size.height == 3
        await pilot.press('ctrl+t')
        await pilot.pause(0.1)
        assert w.size.height == 1


async def test_empty_or_broken_thought(tmp_path):
    async with window(Waiting(tmp_path)) as (app, pilot):
        app.emit('thinking'); app.emit('thought', text='')
        await pilot.pause(0.2)
        assert not any(isinstance(w, Thought) for w in app.items)
        app.emit('thinking'); app.emit('think', text='half a'); app.emit('error', text='engine gone')
        await pilot.pause(0.2)
        assert app.live is None and '· half a' in shown(app) and '✗ engine gone' in shown(app)


async def test_actions_and_results(tmp_path):
    async with window(Waiting(tmp_path)) as (app, pilot):
        app.emit('action', name='click', args={'id': 12, 'why': 'open the first result'}, step=1)
        app.emit('result', text='clicked link "Visit"', ok=True)
        app.emit('action', name='read_page', args={'why': 'read'}, step=2)
        app.emit('result', text='\n'.join(f'row {i}' for i in range(20)), ok=True)
        app.emit('action', name='click', args={'id': 3, 'why': ''}, step=3)
        app.emit('result', text='ERROR: gone', ok=False)
        await pilot.pause(0.2)
        text = shown(app)
        assert '● Click [12]  ·  open the first result\n  └ clicked link "Visit"' in text
        assert 'row 2 … +17 lines (Ctrl+O)' in text and 'row 3' not in text and '└ gone' in text
        await pilot.press('ctrl+o')
        await pilot.pause(0.1)
        assert 'row 19' in shown(app)


async def test_labels():
    assert describe('type_text', {'id': 1, 'text': '4471', 'submit': True, 'why': 'w'}) == ('Type "4471" into [1] ⏎', 'w')
    assert describe('press_keys', {'keys': ['down', 'down', 'left']})[0] == 'Press down, down, left'
    assert describe('search_web', {'query': '2048 game'})[0] == 'Search "2048 game"'
    assert describe('open_url', {'url': 'https://a.b'})[0] == 'Open https://a.b'
    assert {t['function']['name'] for t in TOOLS} <= set(tui.LABELS)
    for name in [*tui.LABELS, 'brand_new']:                          # parameters missing or of the wrong type
        for args in (None, {}, {'id': None, 'keys': 5, 'text': ['x'], 'direction': 3}):
            assert describe(name, args)[0]
    assert describe('brand_new', {'a': 1, 'why': 'x'}) == ('Brand new a=1', 'x')


async def test_confirm(tmp_path):
    class Asks(Waiting):
        async def run(self, text=None):
            self.answer = await self.ask('Pay now?', 'confirm')
            await super().run(text)
    agent = Asks(tmp_path)
    async with window(agent) as (app, pilot):
        await send(app, pilot, 'buy it')
        assert 'y / n' in str(app.prompt.placeholder) and app.query_one('#box').has_class('waiting')
        assert 'Pay now?' in screen(app) and 'Waiting for you' in screen(app)
        await send(app, pilot, 'y')
        assert agent.answer == 'y' and agent.heard == ['buy it', 'y']
        assert 'y / n' not in str(app.prompt.placeholder) and not app.query_one('#box').has_class('waiting')


async def test_typing_while_busy_and_stop(tmp_path):
    agent = Waiting(tmp_path)
    async with window(agent) as (app, pilot):
        await send(app, pilot, 'first')
        await send(app, pilot, 'and also this')
        assert agent.busy and agent.inbox == ['and also this'] and '> and also this' in shown(app)
        await pilot.press('escape')
        await until(pilot, lambda: not agent.busy)
        assert app.state == 'Stopped' and '■ Stopped' in shown(app) and agent.inbox == []
        await send(app, pilot, '/stop')
        assert 'Nothing is running.' in shown(app)


async def test_late_message_starts_a_new_task(tmp_path):
    class Quick(Waiting):
        async def run(self, text=None):
            await asyncio.sleep(0.3)                                 # ends without reading its messages
    agent = Quick(tmp_path)
    async with window(agent) as (app, pilot):
        await send(app, pilot, 'one')
        await send(app, pilot, 'two')
        await until(pilot, lambda: agent.heard == ['one', 'two', 'two'])


async def test_requests_wait_for_the_model(tmp_path):
    agent, go = Waiting(tmp_path), asyncio.Event()

    async def ensure(status):
        status('loading the model 3s')
        await go.wait()
    agent.engine.ensure = ensure
    async with window(agent, loaded=False) as (app, pilot):
        await send(app, pilot, 'early')
        assert agent.heard == [] and 'Loading the model 3s' in screen(app)
        go.set()
        await until(pilot, lambda: agent.heard == ['early'])


async def test_model_does_not_load(tmp_path):
    agent = Waiting(tmp_path)

    async def ensure(status):
        raise RuntimeError('no memory')
    agent.engine.ensure = ensure
    async with window(agent) as (app, pilot):
        await pilot.pause(0.2)
        assert 'could not be loaded: no memory' in shown(app) and not app.holding
    assert agent.closed


async def test_hostile_text(tmp_path):
    async with window(Waiting(tmp_path)) as (app, pilot):
        app.emit('thinking'); app.emit('think', text=EVIL); app.emit('thought', text=EVIL)
        app.emit('action', name='type_text', args={'id': EVIL, 'text': EVIL, 'why': EVIL}, step=1)
        app.emit('result', text=EVIL, ok=False)
        for kind in ('note', 'rethink', 'ask', 'confirm', 'error', 'status', 'never_heard_of'):
            app.emit(kind, text=EVIL)
        app.emit('never_heard_of')
        app.emit('answer', text=EVIL + '\n<b>bold</b>\n[file](file:///C:/x.exe)')
        app.agent.plan = [{'text': EVIL, 'done': False}]
        await send(app, pilot, EVIL)
        everything = screen(app) + shown(app)
        assert '[red]x[/red]' in everything and 'red end' in everything
        assert not any(c in everything for c in '\x1b\x9b\x07\u202e\ud800') and 'title' not in everything
        block = [str(b.render()) for w in app.items if isinstance(w, Markdown) for b in w.children]
        assert '<b>bold</b>' in ' '.join(block)
        opened = []
        app.open_url = lambda url, **kw: opened.append(url)
        app.on_markdown_link_clicked(Markdown.LinkClicked(Markdown(), 'file:///C:/x.exe'))
        assert not opened
    assert clean('a\x1b[2Jb\x1b]0;t\x07c\td') == 'abc    d'


async def test_answer(tmp_path):
    async with window(Waiting(tmp_path)) as (app, pilot):
        app.emit('answer', text='**It is 5**')
        await pilot.pause(0.2)
        assert 'It is 5' in screen(app) and '**' not in screen(app)


async def test_plan(tmp_path):
    agent = Waiting(tmp_path)
    async with window(agent) as (app, pilot):
        assert not app.plan.display
        await send(app, pilot, 'go')
        agent.plan = [{'text': f'part {i}', 'done': i < 9} for i in range(1, 16)]
        app.emit('plan')
        await pilot.pause(0.2)
        rows = [l.plain for l in app.draw_plan(80)]
        assert len(rows) == 8 and '▸ 9. part 9' in rows and '✓ 8. part 8' in rows
        assert app.plan.size.height == 8
        await pilot.press('escape')
        await until(pilot, lambda: not agent.busy)
        assert [l.plain for l in app.draw_plan(80)] == ['Plan: 8 of 15 steps done'] and app.plan.size.height == 1


async def test_pruning_and_scrolling(tmp_path, monkeypatch):
    monkeypatch.setattr(tui, 'MAX_ITEMS', 40)
    async with window(Waiting(tmp_path)) as (app, pilot):
        for i in range(39):
            app.emit('note', text=f'note {i}')
        await pilot.pause(0.3)
        assert app.at_end
        await pilot.press('pageup')
        await pilot.pause(0.1)
        y = app.chat.scroll_offset.y
        app.emit('note', text='later'); app.emit('note', text='later still')
        await pilot.pause(0.2)
        assert app.chat.scroll_offset.y == y and not app.at_end and len(app.items) == 42 and '↓ Ctrl+End' in screen(app)
        await pilot.press('ctrl+end')
        app.emit('note', text='newest')
        await pilot.pause(0.3)
        assert app.at_end and len(app.items) <= 40 and len(app.chat.children) == len(app.items) and 'newest' in screen(app)


async def test_history(tmp_path):
    async with window(Waiting(tmp_path)) as (app, pilot):
        await send(app, pilot, 'one')
        await send(app, pilot, 'two')
        app.prompt.text = 'draft'
        for key, text in (('up', 'two'), ('up', 'one'), ('up', 'one'), ('down', 'two'), ('down', 'draft'), ('down', 'draft')):
            await pilot.press(key)
            assert app.prompt.text == text


async def test_resume_and_new(tmp_path):
    for name, status in (('20260101-a', 'stopped'), ('20260102-b', 'done'), ('20260103-c', 'running')):
        folder = tmp_path / 'sessions' / name
        folder.mkdir(parents=True)
        (folder / 'state.json').write_text(json.dumps({'goal': f'goal {name[-1]}', 'kind': 'task', 'done_when': '', 'plan': [], 'notes': [], 'extra': [], 'history': [],
                                                       'digest': '', 'step': 7, 'active': 1, 'status': status, 'past': [], 'url': None}), encoding='utf-8')
    agent = Waiting(tmp_path)
    async with window(agent) as (app, pilot):
        await send(app, pilot, '/resume')
        assert '1  goal c  (7 steps)' in shown(app) and '2  goal a  (7 steps)' in shown(app) and 'goal b' not in shown(app)
        await send(app, pilot, '/resume 9')
        assert 'from 1 to 2' in shown(app)
        await send(app, pilot, '/resume 2')
        await until(pilot, lambda: agent.heard == ['continue'])
        assert agent.goal == 'goal a' and agent.step == 8 and agent.busy
        await send(app, pilot, '/resume 1')
        assert 'still running' in shown(app)
        agent.past = [['q', 'a']]
        await send(app, pilot, '/new')
        await until(pilot, lambda: not app.holding)
        assert not agent.busy and agent.past == [] and agent.goal == '' and shown(app).strip() == 'New chat.'


async def test_other_commands(tmp_path):
    agent = Waiting(tmp_path)
    async with window(agent) as (app, pilot):
        agent.workspace_file('sub/a.txt').write_text('hello')
        for text in ('/files', '/help', '/show', '/nonsense'):
            await send(app, pilot, text)
        text = shown(app)
        assert str(agent.workspace) in text and 'a.txt  (5 bytes)' in text and '/resume 2' in text
        assert 'no window to show' in text and 'no command /nonsense' in text and agent.heard == []


async def test_think_command(tmp_path):
    agent = Waiting(tmp_path)
    async with window(agent) as (app, pilot):
        assert agent.engine.thinking and 'no thinking' not in screen(app)
        await send(app, pilot, 'work')                               # also while it works
        for text, on in (('/think off', False), ('/think off', False), ('/think', True), ('/think', False), ('/think maybe', False)):
            await send(app, pilot, text)
            await pilot.pause(0.1)
            assert agent.engine.thinking is on and ('no thinking' in screen(app)) is not on
        await send(app, pilot, '/think ON')
        assert agent.engine.thinking and agent.heard == ['work'] and agent.busy


async def test_quit(tmp_path):
    agent = Waiting(tmp_path)
    async with window(agent) as (app, pilot):
        await send(app, pilot, 'work')
        await pilot.press('ctrl+c')
        await pilot.pause(0.1)
        assert 'Ctrl+C again' in screen(app) and app.is_running and agent.busy
        await pilot.press('ctrl+c')
        await until(pilot, lambda: app._exit)
    assert agent.closed and not agent.busy


@pytest.mark.parametrize('size', [(80, 24), (100, 32), (50, 14)])
async def test_whole_run(tmp_path, size):
    agent = FakeAgent(tmp_path, 0.05)
    async with window(agent, size) as (app, pilot):
        await send(app, pilot, 'Find the opening hours')
        await until(pilot, lambda: app.waiting)
        assert app.prompt.region.bottom < size[1] and app.bar.region.bottom == size[1] and 'Waiting for you' in screen(app)
        assert max(w.region.right for w in app.items) <= size[0]
        await pilot.resize_terminal(80, 30)
        await send(app, pilot, 'n')
        await until(pilot, lambda: not agent.busy)
        text = screen(app)
        assert app.state == 'Done' and 'I saved this in museum.md' in text and 'All 3 steps done' in text and 'context' in text
        assert any(isinstance(w, Action) and w.ok is False for w in app.items) and not any(isinstance(w, Line) and w.text == '' for w in app.items)


async def test_windows_command(tmp_path):
    agent = Waiting(tmp_path)
    async with window(agent) as (app, pilot):
        await send(app, pilot, '/windows'); assert agent.front and agent.desktop.real
        await send(app, pilot, '/windows'); assert not agent.front and not agent.desktop.real
        await send(app, pilot, '/windows foreground'); assert agent.front
        await send(app, pilot, '/windows upside'); assert agent.front
        await send(app, pilot, '/windows bg'); assert not agent.front and not agent.heard
