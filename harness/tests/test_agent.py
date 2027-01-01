"""The loop itself, with a scripted model and a pretend screen."""
import asyncio, json
import pytest
from PIL import Image
from harness import agent as A
from harness.browser import ToolError
from harness.rules import ASK, NEVER, Rules
from harness.server import ROOT

pytestmark = pytest.mark.asyncio


class Engine:
    """Plays a list of tool calls. A function in the list gets the messages and returns the call."""
    proc, thinking = None, True
    def __init__(self, calls, plan=None):
        self.calls, self.plan, self.used, self.seen, self.prompts = list(calls), plan, 1000, [], []
    async def ensure(self, status): pass
    async def stop(self): pass
    async def chat(self, messages, tools=None, **kw):
        await asyncio.sleep(0)
        if not tools:
            return {'think': '', 'text': 'SUMMARY', 'calls': []}
        self.seen.append(messages)
        c = self.calls.pop(0) if self.calls else ('wait', {'seconds': 1})
        c = c(messages) if callable(c) else c
        return {'think': 'hm', 'text': '', 'calls': [{'id': 'x', 'name': c[0], 'args': {'why': 'test', **c[1]}}] if c else []}
    async def ask_json(self, prompt, schema, **kw):
        self.prompts.append(prompt)
        if 'kind' in schema['properties']: return self.plan or {'kind': 'task', 'reply': '', 'done_when': 'all is done', 'steps': ['one', 'two']}
        return {'problem': 'p', 'new_approach': 'other way', 'steps': ['new step']}


class Screen:
    kind, dialog = 'browser', None
    def __init__(self): self.n, self.moves, self.label, self.done, self.frozen = 0, True, 'button "Next"', [], False
    quick, hurry, same = False, None, True
    async def same_page(self): return self.same
    async def settle(self): pass
    is_open, pid = True, 10
    async def start(self): self.is_open = True
    async def close(self): pass
    async def look(self):
        return {'head': 'BROWSER: "p" http://x/', 'text': f'screen {self.n}', 'url': 'http://x/', 'visual': False, 'b64': None, 'thumb': Image.new('L', (64, 40), 0)}
    def take_events(self): return []
    async def find(self, id): return {'label': self.label, 'kind': 'button', 'type': '', 'editable': False}
    async def click(self, id, *a): self.done.append(id); self.n += self.moves; return f'clicked {self.label}'
    async def press(self, keys): self.done.append(keys); self.n += self.moves; return 'pressed ' + ', '.join(keys), [] if self.moves else keys
    async def open_url(self, url, incognito=False): self.done.append(url); return 'opened ' + url
    async def read(self): return '\n'.join(f'line {i} about cats' if i == 700 else f'line {i}' for i in range(2000))


class Desk(Screen):
    kind, real = 'desktop', False
    async def rest(self): pass
    async def open_app(self, name): self.done.append(name); return 'opened ' + name
    shown = ()
    async def windows(self): return list(self.shown)
    async def use_window(self, w): self.done.append(w['window']); return 'now in ' + w['app']


def make(tmp_path, calls, **kw):
    log = []
    a = A.Agent(Engine(calls, **kw), lambda k, **d: log.append((k, d)), browser=(b := Screen()), desktop=Desk(), root=tmp_path, start=b)
    return a, log


async def go(a, text, timeout=5):
    a.say(text)
    await asyncio.wait_for(asyncio.shield(a.task), timeout)


async def test_done_is_final(tmp_path):
    a, log = make(tmp_path, [('click', {'id': 1}), ('done', {'evidence': 'it says so', 'result': 'all'}), ('click', {'id': 2})])
    await go(a, 'do it')
    assert a.status == 'done' and a.browser.done == [1] and [d['text'] for k, d in log if k == 'answer'] == ['all']
    assert len(a.engine.prompts) == 1                                # the plan; nobody else is asked whether it is finished
    assert 'Finished when: all is done' in a.engine.seen[1][-1]['content'][0]['text']


async def test_an_old_summary_is_marked_as_old(tmp_path):
    a, log = make(tmp_path, [('done', {'result': 'x'})])
    a.engine.calls.insert(0, lambda m: setattr(a, 'digest', 'no 64 tile was ever seen') or ('click', {'id': 1}))
    await go(a, 'do it')
    assert 'the screen is right' in str(a.engine.seen[1])


async def test_done_is_always_there_whatever_the_plan_says(tmp_path):
    a, log = make(tmp_path, [('click', {'id': 1}), ('step_done', {'step': 1, 'result': 'ok'}), ('done', {'result': 'fin'})], plan={'kind': 'task', 'reply': '', 'done_when': 'the user says stop', 'steps': ['play']})
    await go(a, 'play until you reach 64')                           # the plan got the end wrong; the model saw that it is finished
    assert a.status == 'done' and [d['text'] for k, d in log if k == 'answer'] == ['fin']
    assert 'Finished when: the user says stop' in a.history[-1]['result']


async def test_task_without_an_end_runs_until_stop(tmp_path):
    plan = {'kind': 'task', 'reply': '', 'done_when': 'the user says stop', 'steps': ['play']}
    a, log = make(tmp_path, [('press_keys', {'keys': ['up']})] * 400, plan=plan)
    a.say('play until I say stop')
    while a.step < 60: await asyncio.sleep(0.005)
    a.say('stop')
    await asyncio.wait_for(a.task, 1)
    assert a.status == 'stopped' and len(a.browser.done) >= 59
    n = len(a.browser.done)
    a.say('continue')
    while len(a.browser.done) < n + 5: await asyncio.sleep(0.005)
    a.stop()
    await a.task


async def test_useless_action_is_blocked_then_new_plan(tmp_path):
    a, log = make(tmp_path, [('click', {'id': 1})] * 7 + [('done', {'result': 'ok'})])
    a.browser.moves = False
    await go(a, 'do it')
    assert a.browser.done == [1, 1, 1]                               # twice, then blocked; one fresh try after the new plan
    assert any('BLOCKED' in d['text'] for k, d in log if k == 'result') and any(k == 'rethink' for k, d in log)
    assert any(s['text'] == 'new step' for s in a.plan)


async def test_asks_the_user_when_new_plans_do_not_help(tmp_path):
    a, log = make(tmp_path, [('click', {'id': 1})] * 40)
    a.browser.moves = False
    a.say('do it')
    while not a.asking: await asyncio.sleep(0.005)
    assert any(k == 'ask' for k, d in log)
    a.say('try the menu')
    await asyncio.sleep(0.02)
    assert 'try the menu' in a.extra
    a.stop()
    await a.task


async def test_message_during_work_reaches_the_model(tmp_path):
    a, log = make(tmp_path, [('click', {'id': 1})] * 30)
    a.say('do it')
    while a.step < 3: await asyncio.sleep(0.002)
    a.say('use the blue one')
    n = len(a.engine.seen)
    while len(a.engine.seen) < n + 2: await asyncio.sleep(0.002)
    assert 'use the blue one' in str(a.engine.seen[-1]) and a.busy
    a.stop()
    await a.task


async def test_message_at_the_moment_of_done_is_not_lost(tmp_path):
    a, log = make(tmp_path, [lambda m: a.say('one more thing') or ('done', {'result': 'x'}), ('click', {'id': 5}), ('done', {'result': 'y'})])
    await go(a, 'do it')
    assert a.browser.done == [5] and a.extra == ['one more thing'] and [d['text'] for k, d in log if k == 'answer'] == ['y']


@pytest.mark.parametrize('request_text,answer,clicked', [('look at the page', 'no', []), ('look at the page', 'yes', [1]), ('delete my old draft', None, [1])])
async def test_confirms_what_was_not_asked_for(tmp_path, request_text, answer, clicked):
    a, log = make(tmp_path, [('click', {'id': 1}), ('done', {'result': 'ok'})])
    a.browser.label = 'button "Delete"'
    a.say(request_text)
    if answer:
        while not a.asking: await asyncio.sleep(0.002)
        assert a.browser.done == []
        a.say(answer)
    await a.task
    assert a.browser.done == clicked


async def test_private_apps_need_a_yes(tmp_path):
    a, log = make(tmp_path, [('open_app', {'name': 'WhatsApp'}), ('done', {'result': 'ok'})])
    a.say('tidy up')
    while not a.asking: await asyncio.sleep(0.002)
    a.say('no')
    await a.task
    assert a.desktop.done == []


async def test_long_history_is_summarised_and_notes_stay(tmp_path):
    a, log = make(tmp_path, [('note', {'text': 'code 4711'})] + [('click', {'id': i}) for i in range(40)] + [('done', {'result': 'ok'})])
    async def grow():
        while a.busy:
            a.engine.used = A.compaction.threshold(A.CONTEXT) + 1 if len(a.history) > 25 else 1000
            await asyncio.sleep(0)
    a.say('do it')
    await asyncio.gather(a.task, grow())
    assert a.digest == 'SUMMARY' and len(a.history) < 40 and 'code 4711' in str(a.engine.seen[-1]) and 'SUMMARY' in str(a.engine.seen[-1])


async def test_too_long_for_the_server_is_summarised_and_asked_again(tmp_path):
    def full(m): raise A.Overflow('exceed_context_size_error')
    a, log = make(tmp_path, [('click', {'id': i}) for i in range(5)] + [full, ('click', {'id': 7}), ('done', {'result': 'ok'})])
    a.engine.used = 10**6
    a.compact_if_full = lambda: asyncio.sleep(0)
    await go(a, 'do it')
    assert a.status == 'done' and a.browser.done == [0, 1, 2, 3, 4, 7] and a.digest == 'SUMMARY'


async def test_a_failed_summary_loses_nothing(tmp_path):
    a, log = make(tmp_path, [('click', {'id': i}) for i in range(4)] + [('done', {'result': 'ok'})])
    chat = a.engine.chat
    async def broken(messages, tools=None, **kw): return await chat(messages, tools, **kw) if tools else {'think': '', 'text': '', 'calls': []}
    a.engine.chat, a.engine.used = broken, 10**6
    await go(a, 'do it')
    assert a.status == 'done' and len(a.history) == 4 and a.digest == '' and any('could not summarise' in str(d) for k, d in log)


async def test_saved_and_resumed(tmp_path):
    a, _ = make(tmp_path, [('note', {'text': 'fact'}), ('step_done', {'step': 1, 'result': 'r'})] + [('click', {'id': 1})] * 30)
    a.say('long job')
    while a.step < 6: await asyncio.sleep(0.002)
    a.stop()
    await a.task
    s = A.Agent.sessions(tmp_path)[0]
    assert s['goal'] == 'long job' and s['status'] == 'stopped'
    b, _ = make(tmp_path, [('done', {'result': 'fin'})])
    await b.load(s['path'])
    await go(b, 'continue')
    assert b.status == 'done' and b.notes == ['fact'] and b.plan[0]['done'] and b.goal == 'long job' and 'fact' in str(b.engine.seen[0])


async def test_invalid_replies_do_not_end_the_task(tmp_path):
    a, _ = make(tmp_path, [None, ('no_such_tool', {}), ('click', {}), ('click', {'id': 1}), ('done', {'result': 'ok'})])
    await go(a, 'do it')
    assert a.status == 'done' and a.browser.done == [1]


async def test_files_stay_in_the_work_folder(tmp_path):
    a, _ = make(tmp_path, [])
    for bad in ('../x.txt', 'C:/Windows/x.txt', '..\\..\\x', 'run.bat', ''):
        with pytest.raises(ToolError): a.workspace_file(bad)
    assert a.workspace_file('notes/a.txt').parent.name == 'notes'


async def test_reading_long_pages(tmp_path):
    a, _ = make(tmp_path, [])
    assert 'line 700 about cats' in await a.do_read_page({'find': 'cats'})
    assert 'part 2 of' in await a.do_read_page({'part': 2})


async def test_chat_needs_no_actions(tmp_path):
    a, log = make(tmp_path, [], plan={'kind': 'chat', 'reply': 'Hello!', 'done_when': '', 'steps': []})
    await go(a, 'hi')
    assert a.status == 'chat' and a.engine.seen == [] and ('answer', {'text': 'Hello!'}) in log


async def test_blocked_command_windows():
    from harness.desktop import Desktop
    for name in ('cmd', 'Windows PowerShell', 'Terminal', 'Registry Editor'):
        with pytest.raises(ToolError): await Desktop(dry=True).open_app(name)


# ── live mode ──
class LiveFake(Engine):
    """The live engine: act() instead of chat()."""
    live, context, burst, burst_delay = True, 32768, 1, 0.2
    def __init__(self, calls, **kw): super().__init__(calls, **kw); self.acts, self.ended, self.fail = [], 0, 0
    cold, asked = False, None
    async def end(self): self.ended += 1
    async def act(self, opening, tools, screen, picture, results=None, attention='', goal='', think=False, waiting=lambda: False, on_think=None, tool='', whole=False):
        await asyncio.sleep(0)
        if 'NEW REQUEST' in attention:                               # the plan is made in the same session, before the first action
            p = self.plan or {'kind': 'order', 'text': 't', 'finished_when': 'all is done', 'steps': ['one', 'two']}
            self.asked = attention
            return {'think': '', 'text': '', 'calls': [{'id': 'h', 'name': 'heard', 'args': p}]}
        if self.fail: self.fail -= 1; raise A.EngineError('gone')
        self.acts.append({'opening': opening(), 'result': '\n'.join((results or {}).values()), 'results': results, 'attention': attention, 'think': think, 'goal': goal, 'tool': tool, 'whole': whole})
        c = self.calls.pop(0) if self.calls else None
        if callable(c): c = c()
        return {'think': '', 'text': '', 'calls': [{'id': f'x{i}', 'name': x[0], 'args': x[1]} for i, x in enumerate(c if isinstance(c, list) else [c])] if c else []}


def live(tmp_path, calls, **kw):
    log = []
    return A.Agent(LiveFake(calls, **kw), lambda k, **d: log.append((k, d)), browser=(b := Screen()), desktop=Desk(), root=tmp_path, start=b), log


async def test_live_acts_until_done_then_nothing(tmp_path):
    a, log = live(tmp_path, [('click', {'id': 1}), ('press_keys', {'keys': ['up']}), ('done', {'result': 'ok'}), ('click', {'id': 9})])
    await go(a, 'do it')
    assert a.status == 'done' and a.browser.done == [1, ['up']]      # the call after `done` is never made
    assert 'clicked' in a.engine.acts[1]['result'] and 'TASK: do it' in a.engine.acts[0]['opening']


async def test_live_hears_the_user_and_survives_an_engine_error(tmp_path):
    def speak(): a.inbox.append('only left'); return ('click', {'id': 1})
    a, log = live(tmp_path, [speak, ('done', {'result': 'ok'})])
    a.engine.fail = 1
    await go(a, 'play')
    assert a.status == 'done' and a.engine.ended == 1
    assert 'only left' in a.engine.acts[1]['attention']


async def test_a_question_is_answered_without_a_task_and_a_request_keeps_its_plan(tmp_path):
    a, log = live(tmp_path, [], plan={'text': 'hi', 'kind': 'question', 'reply': 'Hello!', 'steps': []})
    await go(a, 'hi')
    assert a.status == 'chat' and a.engine.acts == [] and ('answer', {'text': 'Hello!'}) in log and 'hi' in a.engine.asked
    a.engine.plan = {'kind': 'order', 'reply': 'On it.', 'steps': ['look'], 'finished_when': 'seen'}
    a.engine.calls = [('done', {'result': 'ok'})]
    await go(a, 'look at it')
    assert a.status == 'done' and ('said', {'text': 'On it.'}) in log and [s['text'] for s in a.plan] == ['look'] and 'Finished when: seen' in a.engine.acts[0]['goal']


async def test_live_finds_another_way_in_the_same_session(tmp_path):
    a, log = live(tmp_path, [('click', {'id': 1})] * 6 + [('replan', {'steps': ['another way']}), ('done', {'result': 'ok'})])
    a.browser.moves = False
    await go(a, 'x')
    tools = [x['tool'] for x in a.engine.acts]
    assert tools.count('replan') == 1 and a.engine.prompts == [] and a.engine.ended == 0 and [s['text'] for s in a.plan] == ['another way']


async def test_live_thinks_only_when_stuck(tmp_path):
    a, log = live(tmp_path, [('click', {'id': 1}), ('click', {'id': 1}), ('done', {'result': 'ok'})])
    a.browser.moves = False
    await go(a, 'x')
    assert [x['think'] for x in a.engine.acts] == [False, True, True]     # long thinking; a short thought is always possible
    assert all('Finished when: all is done' in x['goal'] for x in a.engine.acts)


async def test_no_thinking_reaches_the_live_model(monkeypatch):
    """Off means that no beat allows a thought, and that a running session is opened again with the other instruction."""
    from harness import duplex as D
    beats, opened = [], []
    class Session:
        used, alive = 0, True
        def __init__(self, server): pass
        async def open(self, system, tools, budget=0): opened.append(system)
        async def say(self, text): pass
        async def result(self, call, text): pass
        async def close(self): pass
        async def beat(self, picture, require, calls=1, tiles=1, audio=None, silent=False, tool=''):
            beats.append(require)
            if require == 2 or len(beats) > 50: yield {'type': 'response.tool_call.done', 'tool_call_id': 'c', 'call': {'name': 'wait', 'arguments': {'complete': True}}}
    monkeypatch.setattr(D, 'Live', Session)
    e = D.LiveEngine()
    async def act(**kw): beats.clear(); await e.act(lambda: 'TASK', [], 'screen', None, **kw); return list(beats)
    assert await act() == [1, 2] and await act(think=True) == [1] * 14 + [2] and len(opened) == 1
    e.thinking = False
    assert await act() == [2] and await act(think=True) == [2] and len(opened) == 2
    assert 'think' in opened[0] and 'think' not in opened[1].lower()
    beats.clear(); await e.ask_json('q', {}); assert beats == [2]


async def test_no_thinking_reaches_the_turn_model():
    from harness.engine import Engine as Real
    sent = []
    class Http:
        def stream(self, method, url, json, headers): sent.append(json); raise A.EngineError('enough')
    e = Real('http://127.0.0.1:1'); e.http = Http()
    for on in (True, False):
        e.thinking = on
        with pytest.raises(A.EngineError): await e.chat([], think=500)
    assert sent[0]['chat_template_kwargs'] == {'enable_thinking': True} and sent[0]['thinking_budget_tokens'] == 500
    assert sent[1]['chat_template_kwargs'] == {'enable_thinking': False} and 'thinking_budget_tokens' not in sent[1]


# ── prompt.md ──
def rules(tmp_path, ask='none', never='none', prompt='Be quick.'):
    f = tmp_path / 'my.md'
    f.write_text(f'# note\nask before: {ask}\nnever: {never}\n---\n{prompt}\n', encoding='utf-8')
    return Rules(f)


async def test_default_rules_are_all_on():
    r = Rules(ROOT / 'prompt.md')
    assert r.ask == set(ASK) and r.never == set(NEVER) and r.prompt.startswith('You are an agent') and all(s in r.prompt for s in NEVER.values())


async def test_own_prompt_reaches_the_model(tmp_path):
    a, log = make(tmp_path, [('done', {'result': 'ok'})])
    a.rules = rules(tmp_path, never='captchas')
    await go(a, 'x')
    system = json.dumps(a.engine.seen[0])
    assert 'Be quick.' in system and 'Never solve a CAPTCHA' in system and 'Never type a password' not in system


async def test_lifted_questions_are_not_asked(tmp_path):
    a, log = make(tmp_path, [('click', {'id': 1}), ('open_app', {'name': 'WhatsApp'}), ('use_real_mouse', {}), ('done', {'result': 'ok'})])
    a.rules, a.browser.label = rules(tmp_path), 'button "Delete"'
    await go(a, 'look at the page')
    assert a.browser.done == [1] and a.desktop.done == ['WhatsApp'] and a.desktop.real and not [k for k, d in log if k in ('ask', 'confirm')]


async def test_file_rules(tmp_path):
    a, log = make(tmp_path, [])
    out = tmp_path / 'elsewhere' / 'x.txt'
    for name in (str(out), '../x.txt', 'run.ps1'):
        with pytest.raises(ToolError): await a.do_write_file({'name': name, 'text': 'x'})
    a.rules = rules(tmp_path)
    assert str(out) in await a.do_write_file({'name': str(out), 'text': 'x'}) and out.read_text() == 'x'
    assert 'saved run.ps1' in await a.do_write_file({'name': 'run.ps1', 'text': 'x'})
    with pytest.raises(ToolError, match='only by the user'): await a.do_write_file({'name': str(a.rules.file), 'text': 'x'})


async def test_command_windows_can_be_allowed():
    from harness.desktop import Desktop
    d = Desktop(dry=True)
    assert d.refused({'exe': 'cmd.exe'})
    d.never = frozenset()
    assert not d.refused({'exe': 'cmd.exe'})


@pytest.mark.parametrize('text,words', [('never: none\n---\nx', 'ask before'), ('ask before: payin\nnever: none\n---\nx', 'payin'), ('ask before: none\nnever: none\nx', '---'), ('ask before: none\nnever: none\nnver: x\n---\nx', 'nver')])
async def test_mistakes_in_the_file_are_reported(tmp_path, text, words):
    (tmp_path / 'p.md').write_text(text)
    with pytest.raises(ValueError, match=words): Rules(tmp_path / 'p.md')
    with pytest.raises(ValueError, match='cannot read'): Rules(tmp_path / 'none.md')


async def test_live_session_starts_afresh_after_a_summary(tmp_path):
    def full(): a.engine.used = 30000; return 'click', {'id': 4}
    def later(): a.engine.used = 1000; return 'click', {'id': 5}
    a, log = live(tmp_path, [('click', {'id': i}) for i in range(4)] + [full, later, ('done', {'result': 'ok'})])
    await go(a, 'do it')
    last = a.engine.acts[-1]['opening']
    assert a.status == 'done' and a.digest == 'SUMMARY' and a.engine.ended >= 1
    assert 'SUMMARY' in last and 'id=5' in last and 'id=0' not in last


async def test_live_waits_by_itself_when_the_page_is_not_ready(tmp_path):
    a, log = live(tmp_path, [('click', {'id': 1}), ('wait', {}), ('wait', {}), ('click', {'id': 2}), ('wait', {}), ('done', {'result': 'ok'})])
    turns = []
    async def pause(n): turns.append(n)
    a.browser.pause = pause
    await go(a, 'do it')
    assert a.status == 'done' and turns == [1, 2, 1] and a.browser.done == [1, 2]


async def test_the_user_ends_a_wait(tmp_path):
    a, log = live(tmp_path, [('wait', {}), ('done', {'result': 'ok'})])
    async def pause(n): await asyncio.sleep(30)
    a.browser.pause = pause
    a.say('look at the page')
    while a.step < 1: await asyncio.sleep(0.002)
    a.say('go on'); await asyncio.wait_for(a.task, 3)
    assert a.status == 'done'


async def test_live_tools_leave_out_why_except_for_questions():
    need = {t['function']['name']: t['function']['parameters']['required'] for t in A.LIVE_TOOLS}
    assert need['click_at'] == ['why', 'x', 'y'] and need['click'] == ['id'] and 'why' in need['use_real_mouse'] and 'why' in A.NEEDED['click']['required']
    assert next(t for t in A.LIVE_TOOLS if t['function']['name'] == 'wait')['function']['parameters']['properties'] == {}


def bursting(tmp_path, *calls):
    a, log = live(tmp_path, list(calls) + [('done', {'result': 'ok'})])
    a.engine.burst = 3
    return a, log


async def test_burst_up_to_the_limit_from_one_look(tmp_path):
    a, log = bursting(tmp_path, [('click', {'id': 1}), ('press_keys', {'keys': ['up']}), ('click', {'id': 3}), ('click', {'id': 4})], ('click', {'id': 5}))
    looks, look, hurry, click = [], a.browser.look, [], a.browser.click
    async def counted(): looks.append(len(a.browser.done)); return await look()
    async def noted(id, *k): hurry.append(a.browser.hurry); return await click(id, *k)
    a.browser.look, a.browser.click = counted, noted
    await go(a, 'do it')
    assert a.browser.done == [1, ['up'], 3, 5] and looks == [0, 0, 3, 4]     # fewer than the limit is fine too
    assert hurry == [0.2, None, None] and a.browser.hurry is None            # only between the actions of a burst
    assert a.engine.acts[1]['results']['x3'].startswith('Not done: at most 3')


async def test_without_bursts_only_the_first_call_counts(tmp_path):
    a, log = live(tmp_path, [[('click', {'id': 1}), ('click', {'id': 2})], ('done', {'result': 'ok'})])
    await go(a, 'do it')
    assert a.browser.done == [1] and a.engine.acts[1]['results']['x1'].startswith('Not done')


async def test_burst_ends_at_a_failure_or_a_new_page(tmp_path):
    a, log = bursting(tmp_path, [('click', {'id': 1}), ('click', {'id': 2}), ('click', {'id': 3})])
    click = a.browser.click
    async def broken(id, *k):
        if id == 2: raise ToolError('gone')
        return await click(id, *k)
    a.browser.click = broken
    await go(a, 'do it')
    assert a.browser.done == [1] and 'failed' in a.engine.acts[1]['results']['x2']
    a, log = bursting(tmp_path / 'b', [('click', {'id': 1}), ('click', {'id': 2})])
    a.browser.same = False
    await go(a, 'do it')
    assert a.browser.done == [1] and 'another page' in a.engine.acts[1]['results']['x1']


async def test_burst_cannot_end_the_task_unseen(tmp_path):
    a, log = bursting(tmp_path, [('click', {'id': 1}), ('done', {'result': 'early'})])
    await go(a, 'do it')
    assert [d['text'] for k, d in log if k == 'answer'] == ['ok'] and 'first see' in a.engine.acts[1]['results']['x1']


async def test_burst_in_a_windows_app(tmp_path):
    """With the real Desktop class; only its helper program is replaced."""
    from harness.desktop import Desktop
    d, ops, now = Desktop(), [], {'window': 5}
    async def raw(op, **args):
        ops.append(op)
        w = {'window': now['window'], 'pid': 1, 'exe': 'app.exe', 'title': 'App', 'minimized': False, 'frame': [0, 0, 100, 100]}
        if op == 'bg.list': return [w | {'app': 'App'}]
        seen = {'app': {'name': 'App'}, 'window': w, 'elements': [{'id': 'e1', 'role': 'AXButton', 'title': 'One'}, {'id': 'e2', 'role': 'AXButton', 'title': 'Two'}]}
        return {'window': w | {'hung': False}, 'seen': seen, 'shot': None} if op == 'bg.look' else w
    d.raw, d.window, d.pid = raw, 5, 1
    await d.look()
    assert d.seen and await d.same_page()
    now['window'] = 6                                                # a message box of the app has come up
    assert not await d.same_page()
    now['window'], d.window, clicked = 5, 5, []
    a, log = bursting(tmp_path, [('click', {'id': 1}), ('click', {'id': 2})])
    async def click(id, *k): clicked.append(id); return 'clicked'
    async def allow(*k): pass
    d.click, a.desktop, a.allow = click, d, allow
    d.quick = True
    a.nothing = a.surface = d
    await go(a, 'do it')
    assert clicked == [1, 2] and a.status == 'done'


def unopened(tmp_path, *calls):
    """As in real use: nothing is open, and the browser notes when it is started."""
    a, log = live(tmp_path, list(calls) + [('done', {'result': 'ok'})])
    a.nothing = a.surface = A.Nothing(a.windows)
    a.browser.is_open, a.browser.started = False, []
    async def start(): a.browser.is_open = True; a.browser.started.append(1)
    a.browser.start = start
    return a, log


async def test_the_browser_opens_only_when_the_model_decides_it(tmp_path):
    a, log = unopened(tmp_path, ('open_app', {'name': 'Notepad'}), ('click', {'id': 1}))
    await go(a, 'write something in Notepad')
    assert a.status == 'done' and a.desktop.done == ['Notepad', 1] and not a.browser.started and not a.browser.done
    a, log = unopened(tmp_path / 'b', ('click', {'id': 1}), ('search_web', {'query': 'x'}), ('use_browser', {}), ('go_back', {}), ('wait', {}))
    await go(a, 'do it')
    results = [d['text'] for k, d in log if k == 'result']
    assert len(results) == 5 and all(r.startswith('ERROR') and 'open' in r for r in results) and not a.browser.started
    a, log = unopened(tmp_path / 'c', ('open_app', {'name': 'Chrome'}), ('click', {'id': 1}))
    await go(a, 'do it')
    assert a.browser.started == [1] and a.browser.done == [1] and a.desktop.done == []


async def test_a_closed_browser_is_not_opened_again_by_itself(tmp_path):
    def close(): a.browser.is_open = False; a.browser.look = gone; return ('click', {'id': 1})
    async def gone(): raise ToolError('closed')
    a, log = unopened(tmp_path, ('open_app', {'name': 'Chrome'}), close, ('note', {'text': 'n'}))
    await go(a, 'do it')
    assert a.browser.started == [1] and a.surface is a.nothing and 'The browser was closed. The page was http://x/' in a.engine.acts[2]['attention']


def window(h, app, title, pid=1): return {'window': h, 'app': app, 'title': title, 'pid': pid, 'exe': 'x.exe', 'minimized': False}


async def test_windows_that_are_already_open_can_be_used(tmp_path):
    a, log = unopened(tmp_path, ('use_window', {'number': 2}), ('click', {'id': 1}))
    a.desktop.shown = [window(70, 'Editor', 'a.txt'), window(80, 'Editor', 'b.txt')]
    await go(a, 'what does b.txt say?')
    assert a.status == 'done' and a.desktop.done == [80, 1] and not a.browser.started       # the second window of the same app
    assert '[2] Editor: "b.txt"' in a.engine.asked                  # it knows them when it plans


async def test_window_numbers_stay_and_a_closed_window_is_not_replaced(tmp_path):
    a, log = unopened(tmp_path)
    a.browser.is_open = True
    a.desktop.shown = [window(70, 'Editor', 'a.txt'), window(80, 'Editor', 'b.txt'), window(90, 'Google Chrome', 'own', pid=10)]
    assert await a.windows() == ['[1] Editor: "a.txt"', '[2] Editor: "b.txt"']               # its own browser is not the user's
    a.desktop.shown = a.desktop.shown[1:]
    assert await a.windows() == ['[2] Editor: "b.txt"']
    with pytest.raises(ToolError, match='no open window .1.'): await a.do_use_window({'number': 1})
    assert a.desktop.done == []


async def test_private_windows_need_a_yes(tmp_path):
    a, log = unopened(tmp_path, ('use_window', {'number': 1}))
    a.desktop.shown = [window(70, 'Firefox', 'Chats - WhatsApp')]
    a.say('tidy up')
    while not a.asking: await asyncio.sleep(0.002)
    a.say('no')
    await a.task
    assert a.desktop.done == [] and any(k == 'confirm' for k, d in log)


async def test_using_a_window_leaves_it_where_it_is():
    from harness.desktop import Desktop
    d, ops = Desktop(), []
    async def raw(op, **args):
        ops.append(op)
        return {'window': args['window'], 'pid': 5, 'exe': 'x.exe', 'minimized': False}
    d.raw = raw
    assert 'b.txt' in await d.use_window(window(80, 'Editor', 'b.txt', pid=5)) and d.window == 80 and ops == ['bg.active']
    with pytest.raises(ToolError): await d.use_window(window(81, 'Terminal', 'x') | {'exe': 'cmd.exe'})
    assert d.window == 80


async def test_bursts_are_asked_for_everywhere(tmp_path):
    """Any "one action" left in what the model reads wins over the burst rules."""
    a, log = live(tmp_path, [[('click', {'id': 1}), ('click', {'id': 2})], ('done', {'result': 'ok'})])
    a.engine.burst = 3
    await go(a, 'do it')
    assert a.browser.done == [1, 2] and all('up to 3' in x['goal'] and 'the next action.' not in x['goal'] for x in a.engine.acts)
    assert 'exactly one' not in a.engine.acts[0]['opening']


async def test_compact_when_the_user_asks(tmp_path):
    a, log = live(tmp_path, [('click', {'id': i}) for i in range(6)] + [lambda: a.ask_compact('the prices') and ('click', {'id': 7}), ('done', {'result': 'ok'})])
    a.engine.used = 20000                                            # far from full
    await go(a, 'do it')
    assert a.status == 'done' and a.digest == 'SUMMARY' and a.compacting is None
    assert any(k == 'compacted' and 'summary' in d['text'] for k, d in log)
    assert 'Nothing to compact' in a.ask_compact()                   # finished


async def test_compact_while_stopped_then_go_on(tmp_path):
    a, log = live(tmp_path, [('click', {'id': i}) for i in range(8)] + [lambda: a.stop() or ('click', {'id': 9}), ('done', {'result': 'ok'})])
    await go(a, 'do it')
    assert a.status == 'stopped'
    a.engine.used = 20000
    assert a.ask_compact() == ''
    a.say('continue')                                                # typed while it summarises
    await asyncio.wait_for(a.task, 5)
    assert a.digest == 'SUMMARY' and a.status == 'done'


def test_look_is_one_request_and_tells_when_the_app_hangs():
    from harness.browser import ToolError
    from harness.desktop import Desktop
    async def main():
        d, ops = Desktop(), []
        w = {'window': 7, 'pid': 5, 'exe': 'app.exe', 'title': 'T', 'minimized': True, 'hung': False}
        async def raw(op, **args):
            ops.append(op)
            if op == 'bg.active': return dict(w)
            if op == 'bg.ready': w['minimized'] = False; return {}
            if w['minimized']: return {'window': dict(w)}
            return {'window': dict(w), 'shot': None, 'seen': {'app': {'name': 'App'}, 'window': {'title': 'T', 'frame': [0, 0, 9, 9]}, 'elements': [{'id': 'e3', 'role': 'AXButton', 'title': 'One'}]}}
        d.raw, d.window, d.pid = raw, 7, 5
        s = await d.look()
        assert ops == ['bg.look', 'bg.active', 'bg.ready', 'bg.look'] and s['text'] == '[3] button "One"' and s['b64'] is None
        w['hung'] = True; ops.clear(); s = await d.look()
        assert ops == ['bg.look'] and 'DOES NOT RESPOND' in s['text'] and '[3] button "One"' in s['text']
        d.never = {'command windows'}; w['exe'] = 'cmd.exe'
        try: await d.look(); assert False
        except ToolError: pass
    asyncio.run(main())


async def test_foreground_or_background(tmp_path):
    from types import SimpleNamespace
    a, log = live(tmp_path, [('done', {'result': 'ok'})])
    shown, pressed = [], []
    async def show(): shown.append(1)
    async def press(keys): pressed.append(keys); return 'pressed', []
    a.browser = SimpleNamespace(show=show, is_open=True); a.desktop = SimpleNamespace(real=False, press=press)
    a.surface = None
    await a.enter(a.browser); assert not shown                       # in the background nothing comes up
    a.place(True); assert a.desktop.real
    a.surface = None; await a.enter(a.browser); await a.enter(a.browser); assert shown == [1]      # once, then it is the user's to move
    a.rules.never = {'command windows': ''}
    with pytest.raises(ToolError, match='open_app'): await a.do_press_keys({'keys': ['win+r']})
    a.rules.never = {}
    await a.do_press_keys({'keys': ['win+r']}); assert pressed == [['win+r']] and a.surface is a.desktop
    a.place(False)
    with pytest.raises(ToolError, match='foreground'): await a.do_press_keys({'keys': ['Win']})


async def test_real_input_goes_only_to_the_app_in_front():
    from harness.desktop import Desktop
    d, ops = Desktop(), []
    now = {'there': False, 'ms': 9000, 'front': True, 'window': 7}
    async def raw(op, **args):
        ops.append(op)
        return {'user.idle': {'there': now['there'], 'ms': now['ms'], 'window': now['window'], 'pid': 1}, 'window.front': {'front': now['front']}}.get(op, {'window': args.get('window'), 'pid': 1, 'exe': 'a.exe', 'minimized': False})
    d.raw, d.real, d.quick, d.window, d.pid, d.delay = raw, True, True, 7, 1, lambda: 0
    await d.send('mouse.click', x=1, y=1); assert ops == ['user.idle', 'window.front', 'mouse.click']
    ops.clear(); now['front'] = False
    with pytest.raises(ToolError, match='front'): await d.send('mouse.click', x=1, y=1)
    assert 'mouse.click' not in ops
    now.update(there=True, window=8, ms=100)                         # the user has just gone to another window: the agent stays with its app
    await d.settle(); assert d.window == 7
    now['ms'] = 9000                                                 # our own action led there
    await d.settle(); assert d.window == 8


def test_place_of_the_windows():
    from harness.options import windows
    assert windows('foreground') and windows('FG') and windows('fore') and not windows('background') and not windows('bg')
    with pytest.raises(ValueError): windows('g')
