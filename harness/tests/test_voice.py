"""/voice with a scripted microphone and model. Needs no sound device, no server and no window."""
import array, asyncio, base64, time
import pytest
from harness import agent as A, duplex as D, voice as V
from harness.tests.test_agent import live
from harness.tui import Tui


pytestmark = pytest.mark.asyncio


class FakeMic(V.Mic):
    name = 'Test mic'
    def __init__(self, *seconds):
        self.reset(); self.last = time.monotonic() + 3600
        for s in seconds: self.add(s)
    def add(self, loud, seconds=1, ends=False):
        """Steady sound. ends: with the pause after it."""
        for level, n in ((loud, seconds * V.SECOND), (0, V.PAUSE * ends)):
            for _ in range(round(n)): self._take(array.array('f', [level] * V.BLOCK).tobytes(), V.BLOCK, None, None)
        self.last = time.monotonic() + 3600
    def close(self): self.closed = True


def sound(b64): return array.array('f', base64.b64decode(b64))
def first(b64): return round(next((x for x in sound(b64) if x), 0) * 100)


async def test_only_speech_takes_its_time():
    m = FakeMic(0, 0, 0)
    for _ in range(3):                                               # nobody speaks: a beat never waits for the microphone
        assert set(sound(await asyncio.wait_for(m.second(), 0.1))) == {0} and not m.behind
    waits = asyncio.create_task(m.second(wait=True)); await asyncio.sleep(0.1); assert not waits.done()
    m.add(0.2, 0.5); await asyncio.sleep(0.1); assert not waits.done() and m.talking      # a second of speech is heard in one piece
    m.add(0.2, 0.4); a = sound(await asyncio.wait_for(waits, 1))
    assert len(a) == 16000 and a[0] == 0 and m.behind is False       # with a little of the silence before the first word
    m.add(0.2, 0.05, ends=True); b = sound(await asyncio.wait_for(m.second(), 0.1))
    assert len(b) == 16000 and b[-1] == 0 and m.spoke == V.REMIND    # the end comes at once, filled up with silence
    heard = sum(x != 0 for x in a) + sum(x != 0 for x in b); assert heard == 0.95 * 16000      # nothing is lost
    m.add(0.2, 0.1); m.add(0, 0.5); assert set(sound(await asyncio.wait_for(m.second(), 0.1))) == {0} and m.spoke == V.REMIND      # a click
    m.close(); assert await m.second() is None


async def test_the_level_is_measured():
    m = FakeMic(); m._take(array.array('f', [0.5, -0.5] * 400).tobytes(), 800, None, None)
    assert abs(m.levels[-1] - 0.5) < 1e-6 and len(m.blocks) == 1


def sessions(monkeypatch, script):
    """script(beat number, audio, require) -> messages of that beat."""
    log = {'opened': [], 'beats': [], 'closed': 0, 'results': [], 'silent': [], 'said': [], 'tool': []}
    class Session:
        used, alive = 0, True
        def __init__(self, server): pass
        async def open(self, system, tools, budget=0, mode='omni'): log['opened'].append((system, [t['function']['name'] for t in tools], mode))
        async def say(self, text): log['said'].append(text)
        async def result(self, call, text): log['results'].append(text)
        async def close(self): log['closed'] += 1
        async def beat(self, picture, require=0, calls=1, tiles=1, audio=None, silent=False, tool=''):
            await asyncio.sleep(0)
            log['beats'].append((require, audio and first(audio), bool(picture))); log['silent'].append(silent); log['tool'].append(tool)
            for m in script(len(log['beats'])): yield m
    monkeypatch.setattr(D, 'Live', Session)
    e = D.LiveEngine()
    async def ensure(status=None): pass
    e.ensure = ensure
    return e, log


def call(name, **args): return {'type': 'response.tool_call.done', 'tool_call_id': 'c', 'call': {'name': name, 'arguments': args}}


async def test_everything_said_is_heard_before_it_must_act(monkeypatch):
    e, log = sessions(monkeypatch, lambda n: [call('heard')] if n == 4 else [])
    e.thinking, e.mic = False, FakeMic(0.1, 0.2)
    e.mic.add(0.3, ends=True)
    r = await e.act(lambda: 'TASK', [], 'screen', None)
    assert log['beats'] == [(0, 10, True), (0, 20, True), (0, 30, True), (2, 0, True)] and log['tool'] == ['', '', '', 'heard'] and r['calls'][0]['name'] == 'heard' and 'speak to you live' in log['opened'][0][0]


async def test_without_voice_nothing_changes(monkeypatch):
    e, log = sessions(monkeypatch, lambda n: [call('wait')] if n == 2 else [])
    await e.act(lambda: 'TASK', [], 'screen', None)
    assert log['beats'] == [(1, None, True), (2, None, True)] and log['silent'] == [True, True]


async def test_between_tasks_it_listens_in_the_session_in_which_it_will_work(monkeypatch):
    say = {2: [call('click')], 3: [call('heard', text='open Paint', kind='order', steps=['open it'])]}
    e, log = sessions(monkeypatch, lambda n: say.get(n, []))
    e.mic = m = FakeMic(0, 0)
    async def about(): return 'WINDOWS'
    ear = asyncio.create_task(e.listen(lambda: 'RULES', [], about)); await asyncio.sleep(0.1)
    assert e.opened == 1 and log['beats'] == [] and not ear.done()   # nothing is computed while nobody speaks
    m.add(0.1); m.add(0.1, ends=True)
    assert (await asyncio.wait_for(ear, 2))['steps'] == ['open it'] and log['tool'] == ['', '', 'heard'] and not m.talking
    assert len(log['results']) == 1 and 'First hear' in log['results'][0]      # no action before the request is complete
    assert 'WINDOWS' in log['said'][0]
    say[4] = [call('wait')]; await e.act(lambda: 'RULES', [], 'screen', None)
    assert e.opened == 1 and log['closed'] == 0                      # and the work starts there, without opening another one


async def test_a_session_that_is_being_opened_is_kept(monkeypatch):
    e, log = sessions(monkeypatch, lambda n: [call('wait')])
    opened = D.Live.open
    async def slow(self, *a, **kw): await asyncio.sleep(0.1); await opened(self, *a, **kw)
    monkeypatch.setattr(D.Live, 'open', slow)
    t = asyncio.create_task(e.prepare(lambda: 'RULES', [])); await asyncio.sleep(0.02); t.cancel()
    await e.act(lambda: 'RULES', [], 'screen', None); assert e.opened == 1 and len(log['opened']) == 1


def ears(a, *words):
    """The agent listens and hears these, one after another."""
    a.engine.mic, words, a.asked = FakeMic(), list(words), []
    async def listen(opening, tools, about):
        a.asked.append(await about())
        if not words: await asyncio.sleep(60)
        return {'text': words.pop(0), 'kind': 'order', 'steps': ['one'], 'finished_when': 'all is done'}
    a.engine.listen = listen


async def until(a, test, seconds=5):
    end = time.time() + seconds
    while not test():
        assert time.time() < end
        a.hark(); await asyncio.sleep(0.005)


async def test_a_spoken_request_starts_a_task_and_answers_a_question(tmp_path):
    a, log = live(tmp_path, [('ask_user', {'question': 'Which one?'}), ('done', {'result': 'ok'})])
    ears(a, 'do it', 'the red one')
    await until(a, lambda: a.status == 'done' and not a.busy)
    assert a.goal == 'do it' and 'the red one' in str(a.history) and 'Open windows' in a.asked[0] and 'Which one?' in a.asked[1]
    assert [d['text'] for k, d in log if k == 'heard'] == ['do it', 'the red one']
    await until(a, lambda: a.ear)                                    # and it listens again
    a.voice(False); assert a.ear is None and a.mic is None


async def test_permission_is_never_given_by_voice(tmp_path):
    a, log = live(tmp_path, [('open_app', {'name': 'WhatsApp'}), ('done', {'result': 'ok'})])
    ears(a, 'tidy up', 'yes')
    await until(a, lambda: a.asking)
    for _ in range(30): a.hark(); await asyncio.sleep(0.002)
    assert a.ear is None and not a.asking.done() and a.desktop.done == []
    a.say('no'); await a.task
    a.voice(False)


async def test_what_is_said_during_a_task_is_kept_and_stop_stops(tmp_path):
    a, log = live(tmp_path, [('heard', {'text': 'only the blue ones', 'kind': 'order', 'steps': ['sort the blue ones'], 'finished_when': 'the blue ones are sorted'}), ('click', {'id': 1}),
                             ('heard', {'text': 'how many are there?', 'kind': 'question'}), ('heard', {'text': 'how many are there?', 'kind': 'question', 'reply': 'Three.'}), ('heard', {'text': 'dinner at seven', 'kind': 'not_to_me'}), ('heard', {'text': 'leave it now', 'kind': 'stop'}), ('click', {'id': 2})])
    a.engine.mic = FakeMic()
    a.say('do it'); await asyncio.wait_for(a.task, 5)
    assert a.status == 'stopped' and a.extra == ['only the blue ones'] and a.browser.done == [1]
    assert [s['text'] for s in a.plan] == ['sort the blue ones'] and 'the blue ones are sorted' in a.engine.acts[1]['goal'] and 'sort the blue ones' in a.engine.acts[1]['attention']
    assert [h['user'] for h in a.history if 'user' in h] == ['only the blue ones', 'how many are there?'] and a.extra == ['only the blue ones']
    assert [d['text'] for k, d in log if k == 'said'] == ['Three.'] and a.status == 'stopped'


async def test_speech_is_followed_from_start_to_end():
    m = FakeMic()
    def feed(*levels): return [m._ends(x) for x in levels]
    assert not any(feed(*[0.001] * 40)) and not any(feed(0.3, 0.001, 0.001)) and not m.talking      # a click is no speech
    assert not any(feed(*[0.1] * 20, *[0.001] * 8, *[0.1] * 10)) and m.talking                      # a short pause does not end it
    ended = feed(*[0.001] * 20)
    assert ended.count(True) == 1 and not m.talking
    for _ in range(3000): m._ends(0.05)                              # steady music becomes background
    assert m.since is None or not any(feed(*[0.05] * 5)) and m._ends(0.05) is False


async def test_it_is_reminded_until_it_takes_in_what_was_said(monkeypatch):
    e, log = sessions(monkeypatch, lambda n: [call('wait')] if n in (2, 3, 4, 5) else [])
    e.mic, e.thinking = FakeMic(), False
    e.mic.add(0.2, ends=True)
    for _ in range(4): await asyncio.wait_for(e.act(lambda: 'TASK', [], 'screen', None), 5)
    assert sum(D.SPOKE in t for t in log['said'] + log['results']) == V.REMIND and not e.mic.talking and log['tool'].count('heard') == V.REMIND      # not for ever: it may have been noise
    assert all(log['silent'])                                        # it answers in text, with heard


async def test_a_task_does_not_end_while_the_user_speaks(tmp_path):
    a, log = live(tmp_path, [('done', {'result': 'early'}), ('heard', {'text': 'and the red ones', 'kind': 'order', 'steps': ['the red ones']}), ('done', {'result': 'ok'})])
    m = a.engine.mic = FakeMic(); m.spoke = 1
    a.engine.calls[1] = lambda: ('heard', {'text': 'and the red ones', 'kind': 'order', 'steps': ['the red ones']})
    a.say('do it'); await asyncio.wait_for(a.task, 5)
    assert [d['text'] for k, d in log if k == 'answer'] == ['ok'] and a.extra == ['and the red ones']


async def test_a_typed_message_is_taken_in_the_same_way(tmp_path):
    def write(): a.inbox.append('only left'); return ('click', {'id': 1})
    a, log = live(tmp_path, [write, ('heard', {'text': 'only left', 'kind': 'order', 'steps': ['go left']}), ('done', {'result': 'ok'})])
    a.say('play'); await asyncio.wait_for(a.task, 5)
    assert 'Call heard now' in a.engine.acts[1]['attention'] and a.extra == ['only left'] and [s['text'] for s in a.plan] == ['go left'] and not a.typed


async def test_a_typed_question_is_answered_and_not_kept_as_an_order(tmp_path):
    def write(): a.inbox.append('how many?'); return ('click', {'id': 1})
    a, log = live(tmp_path, [write, ('heard', {'text': 'how many?', 'kind': 'question', 'reply': 'Two.'}), ('done', {'result': 'ok'})])
    a.say('play'); await asyncio.wait_for(a.task, 5)
    assert [d['text'] for k, d in log if k == 'said'] == ['Two.'] and a.extra == []


async def test_a_lost_microphone_turns_voice_off(tmp_path):
    a, log = live(tmp_path, [])
    ears(a); a.mic.last = 0
    a.hark()
    assert a.mic is None and a.ear is None and any(k == 'voice' for k, d in log)


async def test_the_meter_shows_only_while_voice_is_on(tmp_path, monkeypatch):
    a, _ = live(tmp_path, [])
    async def ensure(status=None): pass
    async def listen(*a): await asyncio.sleep(60)
    a.engine.ensure, a.engine.listen, a.engine.last = ensure, listen, {}
    monkeypatch.setattr(A, 'Mic', lambda: FakeMic())
    app = Tui(a)
    async with app.run_test(size=(100, 30)) as p:
        await p.pause(0.2); assert not app.meter.display and a.mic is None      # off by default
        await p.press(*'/voice', 'enter'); await p.pause(0.3)
        a.mic.levels.extend([0.2] * 8); await p.pause(0.2)
        text = app.meter.render().plain
        assert app.meter.display and '●' in text and text.count('▁') >= 5 and '█' not in text[:5] and any(c in text for c in '▅▆▇█') and app.meter.size.height == 1
        app.prompt.focus(); await p.press(*'/voice', 'enter'); await p.pause(0.3)
        assert not app.meter.display and a.mic is None


async def test_no_voice_in_turn_mode():
    from harness.engine import Engine
    assert not hasattr(Engine, 'mic')
