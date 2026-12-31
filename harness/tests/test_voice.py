"""/voice with a scripted microphone and model. Needs no sound device, no server and no window."""
import asyncio, base64, time
from collections import deque
import pytest
from harness import agent as A, duplex as D, voice as V
from harness.tests.test_agent import live
from harness.tui import Tui


pytestmark = pytest.mark.asyncio


class FakeMic(V.Mic):
    name = 'Test mic'
    def __init__(self, *seconds):
        self.blocks, self.levels, self.closed, self.last = deque(maxlen=V.KEEP * V.SECOND), deque([0.0] * 16, maxlen=16), False, time.monotonic() + 3600
        for s in seconds: self.add(s)
    def add(self, loud):
        self.blocks.extend([(bytes([int(loud * 100)]) * V.BLOCK * 4, loud)] * V.SECOND)
    def close(self): self.closed = True


def first(b64): return base64.b64decode(b64)[0]


async def test_a_second_is_exactly_one_second_and_late_silence_is_left_out():
    m = FakeMic(0, 0.2, 0, 0.3)
    a = await m.second(); assert len(base64.b64decode(a)) == 64000 and first(a) == 20 and m.behind
    assert first(await m.second()) == 30 and not m.behind            # the pause between them is gone, the speech is not
    m.add(0); assert first(await m.second()) == 0                    # not late: silence is sent like everything else
    m.close(); assert await m.second() is None


async def test_the_level_is_measured():
    import array
    m = FakeMic(); m._take(array.array('f', [0.5, -0.5] * 400).tobytes(), 800, None, None)
    assert abs(m.levels[-1] - 0.5) < 1e-6 and len(m.blocks) == 1


def sessions(monkeypatch, script):
    """script(beat number, audio, require) -> messages of that beat."""
    log = {'opened': [], 'beats': [], 'closed': 0, 'results': []}
    class Session:
        used = 0
        def __init__(self, server): pass
        async def open(self, system, tools, budget=0, mode='omni'): log['opened'].append((system, [t['function']['name'] for t in tools], mode))
        async def say(self, text): pass
        async def result(self, call, text): log['results'].append(text)
        async def close(self): log['closed'] += 1
        async def beat(self, picture, require=0, calls=1, tiles=1, audio=None):
            await asyncio.sleep(0)
            log['beats'].append((require, audio and first(audio), bool(picture)))
            for m in script(len(log['beats'])): yield m
    monkeypatch.setattr(D, 'Live', Session)
    e = D.LiveEngine()
    async def ensure(status=None): pass
    e.ensure = ensure
    return e, log


def call(name, **args): return {'type': 'response.tool_call.done', 'tool_call_id': 'c', 'call': {'name': name, 'arguments': args}}


async def test_everything_said_is_heard_before_it_must_act(monkeypatch):
    e, log = sessions(monkeypatch, lambda n: [call('wait')] if n == 3 else [])
    e.thinking, e.mic = False, FakeMic(0.1, 0.2, 0.3)
    r = await e.act(lambda: 'TASK', [], 'screen', None)
    assert log['beats'] == [(0, 10, True), (0, 20, True), (2, 30, True)] and r['calls'][0]['name'] == 'wait' and 'call heard' in log['opened'][0][0]


async def test_without_voice_nothing_changes(monkeypatch):
    e, log = sessions(monkeypatch, lambda n: [call('wait')] if n == 2 else [])
    await e.act(lambda: 'TASK', [], 'screen', None)
    assert log['beats'] == [(1, None, True), (2, None, True)] and 'heard' not in log['opened'][0][0]


async def test_listening_passes_on_the_words(monkeypatch):
    e, log = sessions(monkeypatch, lambda n: [call('request', text=' ')] if n == 1 else [call('request', text='open Paint')] if n == 3 else [])
    assert await e.listen(FakeMic(0.1, 0.1, 0.1), 'Which app?') == 'open Paint'
    system, tools, mode = log['opened'][0]
    assert 'Which app?' in system and tools == ['request'] and mode == 'audio' and not log['beats'][0][2] and len(log['results']) == 1 and log['closed'] == 1


def ears(a, *words):
    """The agent listens and hears these, one after another."""
    a.engine.mic, words, a.asked = FakeMic(), list(words), []
    async def listen(mic, question=''):
        a.asked.append(question)
        if not words: await asyncio.sleep(60)
        return words.pop(0)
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
    assert a.goal == 'do it' and 'the red one' in str(a.history) and a.asked[:2] == ['', 'Which one?']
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
    a, log = live(tmp_path, [('heard', {'text': 'only the blue ones'}), ('click', {'id': 1}), ('heard', {'text': 'stop'}), ('click', {'id': 2}), ('done', {'result': 'ok'})])
    a.engine.mic = FakeMic()
    a.say('do it'); await asyncio.wait_for(a.task, 5)
    assert a.status == 'stopped' and a.extra == ['only the blue ones'] and a.browser.done == [1] and 'only the blue ones' in a.engine.acts[1]['attention']


async def test_a_lost_microphone_turns_voice_off(tmp_path):
    a, log = live(tmp_path, [])
    ears(a); a.mic.last = 0
    a.hark()
    assert a.mic is None and a.ear is None and any(k == 'voice' for k, d in log)


async def test_the_meter_shows_only_while_voice_is_on(tmp_path, monkeypatch):
    a, _ = live(tmp_path, [])
    async def ensure(status=None): pass
    async def listen(mic, question=''): await asyncio.sleep(60)
    a.engine.ensure, a.engine.listen, a.engine.last = ensure, listen, {}
    monkeypatch.setattr(A, 'Mic', lambda: FakeMic(0.1))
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
