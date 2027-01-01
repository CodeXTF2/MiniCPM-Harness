"""The loop. The model chooses the next action and decides when the task is finished. The system prompt is in prompt.md (rules.py).

look at the screen -> model picks exactly one tool -> run it -> note what changed -> repeat, until the model calls `done`.
History holds short action results. The current screen is sent fresh each turn and never kept, so hundreds of steps fit.
"""
import asyncio, contextlib, json, re, time
from pathlib import Path
import httpx
from websockets.exceptions import WebSocketException
from . import compaction
from .browser import Browser, ToolError, picture_change
from .desktop import Desktop
from .compaction import Overflow
from .engine import CONTEXT, image_part
from .rules import Rules
from .voice import Mic
from .server import DATA, EngineError

STOP = re.compile(r"^(please |ok |okay )?(stop|halt|cancel|abort|enough|that'?s enough|stop (it|that|now|playing|please|everything))[.! ]*$", re.I)
GO_ON = re.compile(r"^(please |ok |okay )?(continue|go on|resume|carry on|keep going)[.! ]*$", re.I)

S, I, B = {'type': 'string'}, {'type': 'integer'}, {'type': 'boolean'}
WHY = {'why': {'type': 'string', 'description': 'In a few words: what this is for'}}


def tool(name, description, params=None, need=()):
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': WHY | (params or {}), 'required': ['why', *need]}}}


TOOLS = [
    tool('search_web', 'Search Google. Your browser must be open. incognito as in open_url', {'query': S, 'incognito': B}, ['query']),
    tool('open_url', 'Open a web address. This opens your browser if it is closed. incognito opens it in an incognito window, which stays in use until you switch tabs; use it only when the user asks for it', {'url': S, 'incognito': B}, ['url']),
    tool('click', 'Click a numbered control', {'id': I, 'double': B, 'right': B}, ['id']),
    tool('click_at', 'Click a point on the picture. x and y are 0 to 1000 from the top left', {'x': I, 'y': I, 'double': B}, ['x', 'y']),
    tool('drag', 'Press at the first point of the picture, move through the others and let go. For drawing, moving things, sliders. Points are [x, y] from 0 to 1000. For a circle or rectangle choose that shape in the app first, then drag from corner to corner',
         {'points': {'type': 'array', 'items': {'type': 'array', 'items': I, 'minItems': 2, 'maxItems': 2}, 'minItems': 2, 'maxItems': 40}}, ['points']),
    tool('type_text', 'Type into a numbered field. Replaces its content unless append is true. submit presses Enter afterwards', {'id': I, 'text': S, 'submit': B, 'append': B}, ['id', 'text']),
    tool('press_keys', 'Press keys one after another, for example ["down"] or ["ctrl+a","delete"]. 1 to 10 keys', {'keys': {'type': 'array', 'items': S, 'minItems': 1, 'maxItems': 10}}, ['keys']),
    tool('choose_option', 'Choose an option in a select list on a web page', {'id': I, 'option': S}, ['id', 'option']),
    tool('scroll', 'Scroll the page', {'direction': {'type': 'string', 'enum': ['down', 'up', 'left', 'right', 'top', 'bottom']}, 'pages': {'type': 'number'}}, ['direction']),
    tool('go_back', 'Go back to the previous page'),
    tool('switch_tab', 'Show another browser tab, or close it', {'number': I, 'close': B}, ['number']),
    tool('answer_dialog', 'Answer an open message box of a web page', {'accept': B, 'text': S}, ['accept']),
    tool('read_page', 'Get the full text of the whole page, also the parts not on screen. Give find to get only the parts about something', {'find': S, 'part': {'type': 'integer', 'description': 'Which part of a long text, starting at 1'}}),
    tool('wait', 'Do nothing this turn, because something is still loading or running. It ends as soon as something changes. seconds: only to wait for a fixed time', {'seconds': {'type': 'integer', 'minimum': 1, 'maximum': 60}}),
    tool('open_app', 'Open or switch to an installed Windows app by its name, such as Notepad. "Chrome" opens your own browser, not a window of the user', {'name': S}, ['name']),
    tool('list_windows', 'List all windows that are open on this PC, with their numbers for use_window'),
    tool('use_window', 'Look into a window that is already open and work in it, by its number from the list of open windows', {'number': I}, ['number']),
    tool('use_real_mouse', 'Only when an app ignored background clicks or typing: ask the user to lend you the real mouse and keyboard for this app'),
    tool('use_browser', 'Go back from a Windows app to your browser, if it is open'),
    tool('note', 'Save facts you will need later. Notes are always shown to you', {'text': S}, ['text']),
    tool('step_done', 'Mark a step of the plan as finished, together with all steps before it. If everything is finished call done directly instead', {'step': I, 'result': {'type': 'string', 'description': 'What came out of it'}}, ['step', 'result']),
    tool('replan', 'Replace the unfinished steps of the plan', {'steps': {'type': 'array', 'items': S, 'minItems': 1, 'maxItems': 15}}, ['steps']),
    tool('write_file', 'Save text to a file, such as a report or a table. A plain name is in the work folder', {'name': S, 'text': S, 'append': B}, ['name', 'text']),
    tool('read_file', 'Read a text file. A plain name is in the work folder', {'name': S}, ['name']),
    tool('ask_user', 'Ask the user and wait for the answer', {'question': S}, ['question']),
    tool('done', 'The whole task is finished. This ends it. Call it as soon as that is so, and not before',
         {'evidence': {'type': 'string', 'description': 'What on the current screen or in the results shows that "Finished when" is reached'}, 'result': {'type': 'string', 'description': 'The complete answer or result for the user'}}, ['evidence', 'result']),
]


def brief(t):
    """For live mode. Leaving out why saves the time to write it; the question before risky actions needs it in two tools. A wait always ends with the next change."""
    f = t['function']
    p, out = f['parameters'], ('why', 'seconds')
    if f['name'] in ('click_at', 'use_real_mouse'):
        return t
    f = f | {'parameters': p | {'properties': {k: v for k, v in p['properties'].items() if k not in out}, 'required': [k for k in p['required'] if k not in out]}}
    return t | {'function': f | {'description': f['description'].split(' seconds: ')[0]}}


HEARD = brief(tool('heard', 'Take in what the user has just said or written to you, once for each time', {
    'text': {'type': 'string', 'description': 'Their words'},
    'kind': {'type': 'string', 'enum': ['order', 'question', 'stop', 'unfinished', 'not_to_me'], 'description': 'order: they tell you what to do or how, now or from now on. question: they want to know something that you can answer right now. stop: they want you to stop working now. unfinished: they stopped in the middle of a sentence and will go on. not_to_me: they talk to somebody else, or there were no words'},
    'reply': {'type': 'string', 'description': 'What you answer them, in a few words. They read it at once, and the task goes on'},
    'steps': {'type': 'array', 'items': S, 'maxItems': 15, 'description': 'For a new request that takes work, or when the plan changes: all steps still to do from now on, 1 to 8 short ones in order. Each is a result to reach, not a single click. Nothing that was not asked for'},
    'finished_when': {'type': 'string', 'description': 'With steps: how to see that everything is finished. If they want it to go on until they say stop, or named no end: the user says stop'}}, ['text', 'kind']))      # only in live mode
LIVE_TOOLS = [*(brief(t) for t in TOOLS), HEARD]
QUIET = ('heard', 'note', 'step_done', 'replan', 'write_file', 'read_file', 'list_windows')     # leave the screen as it is
IN_BURST = ('click', 'click_at', 'type_text', 'press_keys', 'choose_option', 'scroll', 'drag', 'note', 'step_done', 'write_file')   # another action may follow without a look
NEEDED = {t['function']['name']: t['function']['parameters'] for t in [*TOOLS, HEARD]}
ON_SCREEN = {'click', 'click_at', 'drag', 'type_text', 'press_keys', 'choose_option', 'scroll', 'go_back'}

# Words on a control -> words in the request that cover it. Anything else is confirmed with the user first.
RISKY = [
    ('paying', re.compile(r'\b(pay|buy( it)? now|place (your |the )?order|purchase|complete (order|purchase|booking)|confirm (order|payment|booking|purchase)|book now|reserve now|subscribe|start (free )?trial|donate|transfer)\b', re.I), re.compile(r'\b(pay|buy|order|purchase|book|reserve|subscribe|donate|transfer)', re.I), 'spends money or commits you to something'),
    ('deleting', re.compile(r'\b(delete|remove|erase|uninstall|deactivate|empty trash|empty recycle bin|format|reset|discard)\b', re.I), re.compile(r'\b(delete|remove|erase|uninstall|deactivate|empty|clear|clean|format|reset|discard)', re.I), 'deletes something'),
    ('sending', re.compile(r'^(\w+ )?"?(send|send (message|email|now)|post|publish|tweet|reply|share|comment|post (comment|reply))\b', re.I), re.compile(r'\b(send|post|publish|tweet|reply|share|comment|message|email|e-mail|mail|text|tell|write to|write back|answer|respond)', re.I), 'sends or publishes something'),
]
PRIVATE_APPS = re.compile(r'\b(whats\s?app|wechat|weixin|telegram|signal|messenger|discord|slack|teams|outlook|mail|thunderbird|skype|line|viber|1password|bitwarden|keepass\w*)\b', re.I)
MESSAGE_FIELD = re.compile(r'\b(message|reply|comment|write a post|what.s happening|what.s on your mind)\b', re.I)

PLAN = {'type': 'object', 'properties': {
    'kind': {'type': 'string', 'enum': ['chat', 'task']}, 'reply': S, 'done_when': S,
    'steps': {'type': 'array', 'items': S, 'maxItems': 12}}, 'required': ['kind', 'reply', 'done_when', 'steps']}
OLDER = 'Summary of earlier work. It is older than the screen: where they differ, the screen is right, and what it says is needed may be done by now.'
FOCUS = 'An agent controls a computer here: exact facts found (names, numbers, addresses), what is finished and what did not work. Leave out how the screen looks, it will have changed. Do not conclude that something never happened.'
RETHINK = {'type': 'object', 'properties': {'problem': S, 'new_approach': S, 'steps': {'type': 'array', 'items': S, 'minItems': 1, 'maxItems': 10}}, 'required': ['problem', 'new_approach', 'steps']}


def short(s, n):
    s = re.sub(r'\s+', ' ', str(s)).strip()
    return s if len(s) <= n else s[:n - 1] + '…'


class Interrupted(Exception):
    """The user said something while the model was thinking."""


class Nothing:
    """In front of the agent when a task starts: neither the browser nor an app. The model decides what the task needs and opens that."""
    kind, hurry = 'nothing', None
    HOW = 'you are not in any window yet. To see or use one that is already open: use_window with its number, list_windows shows them. If the task needs a website: open_url, or open_app "Chrome" and then search_web. If it needs an installed app: open_app with its name'

    def __init__(self, windows=None):
        self.windows = windows                                       # lists what is open on this PC

    async def look(self):
        rows = await self.windows() if self.windows else []
        return {'head': self.HOW[0].upper() + self.HOW[1:] + '. Otherwise open nothing.', 'text': 'Open windows:\n' + '\n'.join(rows) if rows else '', 'url': 'nothing', 'visual': False, 'b64': None, 'thumb': None}

    async def none(self, *a, **k):
        raise ToolError(self.HOW)

    find = click = click_at = drag = type = press = scroll = read = lift = pause = show = none
    async def settle(self): pass
    async def same_page(self): return True
    def take_events(self): return []


WIN_KEY = re.compile(r'^\s*(win|windows|super|meta)\s*(\+|$)', re.I)


class Agent:
    def __init__(self, engine, emit=lambda kind, **d: None, browser=None, desktop=None, root=None, rules=None, start=None):
        """start: the surface a task begins on, normally none (for tests)."""
        self.engine, self.emit = engine, emit
        self.root = Path(root or DATA)
        self.workspace = self.root / 'workspace'
        self.browser = browser or Browser()
        self.live = getattr(engine, 'live', False)                   # one running session, an action every beat (duplex.py)
        self.desktop = desktop or Desktop(status=lambda s: self.emit('status', text=s))
        self.browser.quick = self.desktop.quick = self.live
        self.browser.delay = self.desktop.delay = lambda: getattr(engine, 'delay', None)      # can change at any time
        self.inbox, self.asking, self.task = [], None, None
        self.question = self.ear = self.ear_for = None               # the open question; who listens while no task runs, and for which question
        self.rules = rules or Rules()
        self.browser.never = self.desktop.never = self.rules.never
        self.front = False                                           # works in the foreground: with the real mouse in apps, and the browser window comes up (/windows)
        self.nothing = start or Nothing(self.windows)
        self.numbers, self.open = {}, {}                             # window -> its number, for good; number -> window, as last listed
        self.failed, self.rows = False, []                           # failed: no session could be opened between tasks; rows: the open windows, for the model
        self.past = []                                               # earlier requests in this chat: (request, result)
        self.reset('')

    def reset(self, goal):
        self.goal, self.done_when = goal, ''
        self.plan, self.notes, self.extra = [], [], []               # plan: {'text','done','result'}; extra: later messages from the user
        self.history, self.digest = [], ''                           # history: {'name','args','result','step'} or {'user': text}
        self.step, self.started, self.active = 0, time.time(), 0.0
        self.surface, self.desktop.real = self.nothing, self.front
        self.hints, self.dead, self.states = [], {}, {}
        self.stale = self.rethinks = self.since_step = 0
        self.show_picture, self.last_url, self.private, self.status, self.presses = True, None, False, 'idle', 0
        self.typed = 0                                               # typed messages that the model has not taken in yet
        self.lost = False                                            # live: an action did not fit the screen, so the model gets to see all of it again
        self.must = ''                                               # live: the tool it has to call next
        self.path = self.compacting = None                           # compacting: the user asked for it (/compact), with this focus

    # ── saving ──
    FIELDS = ('goal', 'done_when', 'plan', 'notes', 'extra', 'history', 'digest', 'step', 'active', 'status', 'past', 'presses')

    def save(self):
        if not self.path:
            name = time.strftime('%Y%m%d-%H%M%S-') + (re.sub(r'\W+', '-', self.goal.lower())[:40].strip('-') or 'task')
            self.path = self.root / 'sessions' / name
            self.path.mkdir(parents=True, exist_ok=True)
        d = {k: getattr(self, k) for k in self.FIELDS} | {'url': self.last_url if self.surface is self.browser else None, 'private': self.private}
        tmp = self.path / 'state.tmp'
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding='utf-8')
        tmp.replace(self.path / 'state.json')

    def log(self, **d):
        if self.path:
            with open(self.path / 'log.jsonl', 'a', encoding='utf-8') as f:
                f.write(json.dumps({'t': round(time.time(), 1), 'step': self.step, **d}, ensure_ascii=False) + '\n')

    @staticmethod
    def sessions(root=None):
        out = []
        for f in sorted((Path(root or DATA) / 'sessions').glob('*/state.json'), reverse=True):
            try:
                d = json.loads(f.read_text(encoding='utf-8'))
                out.append({'path': f.parent, 'goal': d['goal'], 'status': d['status'], 'step': d['step']})
            except (ValueError, KeyError, OSError):
                pass
        return out

    async def load(self, path):
        d = json.loads((Path(path) / 'state.json').read_text(encoding='utf-8'))
        self.reset(d['goal'])
        for k in self.FIELDS:
            setattr(self, k, d.get(k, getattr(self, k)))
        self.path = Path(path)
        self.hints.append('This task was interrupted and is now resumed. Check the current screen before going on.')
        if (d.get('url') or '').startswith('http'):
            self.hints.append(f'The browser showed {d["url"]}' + (' in incognito' if d.get('private') else '') + '. Open that again if the task still needs it.')

    # ── the user ──
    @property
    def busy(self):
        return self.task is not None and not self.task.done()

    def say(self, text):
        """Everything the user types, at any time."""
        text = text.strip()
        self.deaf()
        if STOP.match(text):
            return self.stop()
        if self.asking and not self.asking.done():
            return self.asking.set_result(text)
        if self.busy:
            self.inbox.append(text)
            return
        self.task = asyncio.create_task(self._guarded(self.take(text)))

    def take(self, text):
        """Work on what the user typed: go on with the task, or start a new one."""
        return self.run(None if GO_ON.match(text) and self.goal and self.status not in ('done', 'chat') else text)

    def ask_compact(self, focus=''):
        """/compact, at any time. focus: what the summary should pay attention to. Returns what to tell the user."""
        if self.busy:
            self.compacting = focus
            return 'It will compact after the current action.'
        if not self.history or self.status in ('done', 'chat', 'idle'):
            return 'Nothing to compact: no task is open, and a new one starts with an empty context.'
        self.deaf()
        self.task = asyncio.create_task(self._guarded(self.compact_now(focus)))
        return ''

    async def compact_now(self, focus):
        await self.try_compact(focus)
        if self.inbox:                                               # typed in the meantime
            await self.take(self.inbox.pop(0))

    def stop(self):
        if self.busy:
            self.task.cancel()

    # ── voice ──
    # During a task the model hears the user in every beat (duplex.act). In between, and while it waits for an answer, the same session listens.
    @property
    def mic(self): return getattr(self.engine, 'mic', None)

    def voice(self, on):
        """Starts or stops the microphone. Raises OSError when there is none."""
        if on and not self.mic:
            self.engine.mic = Mic()
        elif not on and self.mic:
            mic, self.engine.mic = self.mic, None
            self.deaf()
            mic.close()

    def hark(self, may=True):
        """Makes sure that somebody listens when nobody does. The window calls it all the time. may: False while something is loading."""
        if self.mic and not self.mic.alive:
            self.voice(False)
            self.emit('voice', text='The microphone stopped. Voice is off.')
        # Permission is given by typing only: a voice in a video must not be able to give it.
        asked = self.question if self.asking and not self.asking.done() and self.question[0] == 'ask' else None
        want = bool(may and self.live and (self.mic and asked or not self.busy) and (self.mic or getattr(self.engine, 'cold', False)) and not self.failed)
        if self.ear and (not want or self.ear.done() or self.ear_for != (asked, self.mic)):
            self.deaf()
        if want and not self.ear:
            self.ear_for, self.ear = (asked, self.mic), asyncio.create_task(self._listen(asked[1] if asked else '') if self.mic else self._prepare())

    def deaf(self):
        ear, self.ear = self.ear, None
        if ear:
            ear.cancel()

    async def _prepare(self):
        try:
            await self.engine.prepare(self.opening, LIVE_TOOLS)
        except (EngineError, OSError, asyncio.TimeoutError, WebSocketException) as e:
            self.failed = True                                       # the next request tries again, and tells the user what is wrong
            self.log(kind='engine', error=repr(e))

    async def _listen(self, question):
        async def about():
            if question:
                return f'You have asked the user: {question}\nThis is their answer.'
            await self.windows()
            return self.news()
        try:
            a = await self.engine.listen(self.opening, LIVE_TOOLS, about)
        except (EngineError, OSError, asyncio.TimeoutError, WebSocketException) as e:
            self.ear = None
            self.voice(False)
            return self.emit('voice', text=f'Voice is off, the model could not listen: {e}')
        self.ear = None                                              # say() must not stop this very task
        text, kind = str((a or {}).get('text') or '').strip(), (a or {}).get('kind')
        if not text or kind in ('not_to_me', 'unfinished'):          # the window calls hark() again
            return
        self.emit('heard', text=text)
        if question or kind == 'stop' or GO_ON.match(text) or self.busy:
            return self.say(text)
        self.task = asyncio.create_task(self._guarded(self.run(text, a)))

    async def _guarded(self, work):
        t0, self.failed = time.time(), False
        try:
            await work
        except asyncio.CancelledError:
            self.status = 'stopped'
            self.emit('stopped')
        except (EngineError, ToolError) as e:
            self.status = 'error'
            self.emit('error', text=str(e))
        except Exception as e:                                       # keep the chat alive and the work saved
            self.status = 'error'
            self.emit('error', text=f'{type(e).__name__}: {e}')
            self.log(kind='crash', error=repr(e))
        finally:
            self.asking = None
            try:
                await self.desktop.rest()
            except ToolError:
                pass
            self.active += time.time() - t0
            if self.goal:
                self.save()
            self.emit('idle')

    async def ask(self, question, kind='ask'):
        self.asking, self.question = asyncio.get_running_loop().create_future(), (kind, question)
        self.emit(kind, text=question)
        try:
            return await self.asking
        finally:
            self.asking = None

    # ── the model ──
    async def model(self, messages, **kw):
        """A model turn that ends early when the user says something, and survives an engine crash."""
        for attempt in range(3):
            await self.engine.ensure(lambda s: self.emit('status', text=s))
            self.emit('thinking')
            t = asyncio.create_task(self.engine.chat(messages, on_think=lambda s: self.emit('think', text=s), on_text=lambda s: self.emit('think', text=s), **kw))
            try:
                while not t.done():
                    await asyncio.wait({t}, timeout=0.1)
                    if self.inbox and not t.done():
                        raise Interrupted
                r = t.result()
                self.emit('thought', text=r['think'].strip())
                return r
            except (EngineError, OSError) as e:
                error = e
            except Exception as e:
                if type(e).__module__.split('.')[0] not in ('httpx', 'httpcore', 'json'):
                    raise
                error = e
            finally:
                if not t.done():
                    t.cancel()
                    await asyncio.gather(t, return_exceptions=True)
                    self.emit('thought', text='')
            self.log(kind='engine', error=str(error))
            self.emit('status', text='the model had a problem, trying again')
            await asyncio.sleep(1 + attempt)
            self.emit('thought', text='')
            if attempt:                                              # second failure: start it afresh
                await self.engine.stop()
        raise EngineError(f'the model failed three times: {error}')

    def opening(self):
        """What a new live session is told: the task and where things stand."""
        past = ''.join(f'Earlier in this chat the user asked: {short(q, 300)}\nResult: {short(a, 900)}\n\n' for q, a in self.past[-4:])
        if not self.plan or self.status in ('done', 'chat', 'idle') and not self.busy:
            self.told = ''
            return self.rules.prompt + '\n\n' + past + 'There is no task yet. Wait for the user.'
        parts = [self.rules.prompt, past + f'TASK: {self.request()}\nFinished when: {self.done_when}', 'PLAN\n' + self.plan_text()]
        if self.notes:
            parts.append('NOTES\n' + '\n'.join('- ' + n for n in self.notes))
        if self.digest:
            parts.append(OLDER + '\n\n' + compaction.render(self.digest))
        if self.history:
            parts.append('Your last actions, oldest first. This work is done, go on from here:\n' + compaction.serialize(self.history))
        self.told = self.plan_text()
        return '\n\n'.join(parts)

    async def live_turn(self, screen):
        """The next action from the running live session. What the user says goes in at the next beat."""
        for attempt in range(3):
            await self.engine.ensure(lambda s: self.emit('status', text=s))
            self.emit('thinking')
            plan = getattr(self, 'told', '')
            attention = list(self.hints)
            if self.plan_text() != plan:
                attention.append('The plan now:\n' + self.plan_text())
            self.told = self.plan_text()
            most = getattr(self.engine, 'burst', 1)
            goal = f'Finished when: {self.done_when}. Is that so now? Then call done. If not, do ' + ('the next action.' if most == 1 else f'the next actions: all that are already clear from this screen, up to {most}.')
            try:
                r = await self.engine.act(self.opening, LIVE_TOOLS, f'{screen["head"]}\n{screen["text"][:9000] or "(no text)"}', screen['b64'], getattr(self, 'answers', None),
                                          '\n'.join(attention), goal=goal, think=self.stale > 0, waiting=lambda: bool(self.inbox), on_think=lambda s: self.emit('think', text=s), tool='heard' if self.typed else self.must, whole=self.lost)
                self.lost = False
                self.must = ''
                self.emit('thought', text=r['think'].strip())
                if not r['calls'] and self.inbox:
                    raise Interrupted
                return r
            except (EngineError, OSError, asyncio.TimeoutError, WebSocketException) as e:
                error = e
            self.log(kind='engine', error=repr(error))
            self.emit('thought', text='')
            self.emit('status', text='the model had a problem, trying again')
            await self.engine.end()
            await asyncio.sleep(1 + attempt)
            if attempt:
                await self.engine.stop()
        raise EngineError(f'the model failed three times: {error}')

    async def windows(self):
        """A line for each window that is open on this PC, without the agent's own browser and without what is never used."""
        try:
            found = await self.desktop.windows()
        except (ToolError, OSError):                                 # no helper: websites still work
            found = []
        own, self.open = self.browser.pid if self.browser.is_open else None, {}
        for w in found[:30]:
            if w['pid'] != own:
                self.open[self.numbers.setdefault(w['window'], len(self.numbers) + 1)] = w
        self.rows = [f'[{n}] {w["app"]}: "{short(w["title"], 80)}"' + (' (minimized)' if w['minimized'] else '') for n, w in self.open.items()]
        return self.rows

    def news(self, text=''):
        """What the model should know when a request comes in."""
        now = {'browser': 'You are in your own browser.', 'desktop': 'You are in an app window.'}.get(self.surface.kind, 'You are not in any window yet.')
        return (f'NEW REQUEST FROM THE USER: {text}\n' if text else '') + f'{time.strftime("%A %d %B %Y, %H:%M")}. {now} Open windows on this PC:\n' + ('\n'.join(self.rows) or 'none') + ('\nCall heard now.' if text else '')

    async def take_in(self, text):
        """The model reads a new request and plans it, in the session in which it will also work."""
        await self.windows()
        results = None
        for attempt in range(3):
            try:
                screen = await self.look()
                r = await self.engine.act(self.opening, LIVE_TOOLS, f'{screen["head"]}\n{screen["text"][:9000] or "(no text)"}', screen['b64'], results, self.news(text), tool='heard')
                a = next((c['args'] for c in r['calls'] if c['name'] == 'heard' and c['args'] is not None), None)
                if a:
                    return a
                error, results = 'no plan', {c['id']: 'ERROR: not a valid call, so it was not understood. Give the call again' for c in r['calls']}
            except (EngineError, OSError, asyncio.TimeoutError, WebSocketException) as e:
                error = e
                await self.engine.end()
                await asyncio.sleep(1 + attempt)
            self.log(kind='engine', error=repr(error))
        if isinstance(error, Exception):
            raise EngineError(f'the model failed three times: {error}')
        return {'kind': 'order'}

    async def make_plan(self, text):
        now = {'browser': 'The agent is in its own browser now.', 'desktop': 'The agent is in an app window now.'}.get(self.surface.kind, 'The agent is not in any window yet.')
        windows = '\n'.join(await self.windows()) or 'none'
        past = ''.join(f'\nEarlier request: {short(q, 300)}\nResult: {short(a, 700)}\n' for q, a in self.past[-4:])
        p = await self.engine.ask_json(f"""You plan work for an agent that can use a web browser (also incognito), installed Windows apps, any window that is already open, and text files on a Windows PC. The agent does the work itself, by clicking, typing and reading.
Today is {time.strftime('%A %d %B %Y')}.
{past}
New message from the user: {text}

{now} These windows are open on the PC. The agent can look into each of them and work in it:
{windows}

If the user means something that is open there, the work is done in that window. Name the browser in a step only if the task needs another website; something in an installed app is done in that app.
The agent has direct tools for: web search and pages, reading a whole page, clicking and typing, saving and reading text files (no editor needed), and notes.

Give:
- kind: "chat" if it only needs a direct reply (greetings, or questions about you or the earlier results). You cannot see the screen while planning, but the agent can: whatever needs a look at it is a "task". Otherwise "task".
- reply: for chat, the reply. Otherwise empty.
- steps: for a task, 1 to 8 short steps in order, covering everything asked for. Each step is a result to reach, not a single click. Do not add things that were not asked for.
- done_when: how to see that everything is finished. If the user wants it to go on until they say stop, or named no end: "the user says stop".""", PLAN, think=600)
        return p or {'kind': 'task', 'reply': '', 'done_when': 'everything the user asked for is finished', 'steps': [text]}

    def plan_text(self):
        now = next((i for i, s in enumerate(self.plan) if not s['done']), None)
        return '\n'.join(f'{"[x]" if s["done"] else "[>]" if i == now else "[ ]"} {i + 1}. {s["text"]}' + (f'  -> {short(s["result"], 200)}' if s.get('result') else '') for i, s in enumerate(self.plan))

    def request(self):
        return self.goal + ''.join(f'\nThe user added later: {t}' for t in self.extra)

    def messages(self, screen, with_picture):
        past = ''.join(f'Earlier in this chat the user asked: {short(q, 300)}\nResult: {short(a, 900)}\n\n' for q, a in self.past[-3:])
        m = [{'role': 'system', 'content': self.rules.prompt}, {'role': 'user', 'content': past + f'TASK: {self.goal}\nFinished when: {self.done_when}'}]
        if self.digest:
            m.append({'role': 'user', 'content': OLDER + '\n\n' + compaction.render(self.digest)})
        for i, h in enumerate(self.history):
            if 'user' in h:
                m.append({'role': 'user', 'content': f'Message from the user: {h["user"]}'})
                continue
            m.append({'role': 'assistant', 'content': '', 'tool_calls': [{'id': f'c{i}', 'type': 'function', 'function': {'name': h['name'], 'arguments': json.dumps(h['args'], ensure_ascii=False)}}]})
            m.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': h['result']})
        parts = [f'Step {self.step + 1}. {time.strftime("%a %d %b %Y %H:%M")}.', 'PLAN\n' + self.plan_text()]
        if self.notes:
            parts.append('NOTES\n' + '\n'.join('- ' + n for n in self.notes))
        if self.extra:
            parts.append('ADDED BY THE USER\n' + '\n'.join('- ' + n for n in self.extra))
        parts.append(f'CURRENT SCREEN\n{screen["head"]}\n{screen["text"] or "(no text)"}')
        if self.hints:
            parts.append('ATTENTION\n' + '\n'.join(self.hints))
        parts.append(f'Finished when: {self.done_when}. If that is so now, call done. If not, call the one tool that brings the task forward.')
        content = [{'type': 'text', 'text': '\n\n'.join(parts)}]
        if with_picture and screen['b64']:
            content.insert(0, image_part(screen['b64']))
        return m + [{'role': 'user', 'content': content}]

    # ── one task ──
    async def run(self, text=None, heard=None):
        """heard: what the model made of a request it heard itself."""
        if text is not None:
            if self.goal and self.status in ('done', 'unconfirmed'):
                pass                                                 # the result is already in self.past
            elif self.goal and self.status not in ('chat', 'idle') and self.step:
                self.past.append([self.goal, f'({self.status} after {self.step} steps) ' + '; '.join(self.notes[-5:])])
            surface = self.surface
            self.reset(text)
            self.surface = surface
            await self.engine.ensure(lambda s: self.emit('status', text=s))
            if not heard:
                self.emit('status', text='planning')
            if self.live:
                a = heard or await self.take_in(text)
                steps, reply = a.get('steps') if isinstance(a.get('steps'), list) else [], str(a.get('reply') or '').strip()
                p = {'kind': 'chat' if a.get('kind') != 'order' and reply and not steps else 'task', 'reply': reply, 'steps': [str(s) for s in steps], 'done_when': str(a.get('finished_when') or '').strip() or 'everything the user asked for is finished'}
                if reply and p['kind'] == 'task':
                    self.emit('said', text=reply)
            else:
                p = await self.make_plan(text)
            if p['kind'] == 'chat':
                self.status = 'chat'
                self.past.append([text, p['reply']])
                self.emit('answer', text=p['reply'] or 'What would you like me to do?')
                return
            self.done_when = p['done_when']
            self.plan = [{'text': s, 'done': False} for s in p['steps'] or [text]]
        else:
            self.hints.append('The user said to continue.')
        self.status = 'running'
        self.save()
        self.log(kind='start', goal=self.goal, done_when=self.done_when, plan=[s['text'] for s in self.plan])
        self.emit('plan')
        before = await self.look()
        while True:
            while self.inbox:
                self.hear(self.inbox.pop(0))
            screen, r = before, None
            if screen.get('captcha') and 'captchas' in self.rules.never and not any('CAPTCHA' in h for h in self.hints):
                self.hints.append('This page shows a CAPTCHA. You must not solve it. Use another site, or ask_user to solve it in the browser window.')
            picture = bool(self.show_picture or screen['visual'] or self.hints or screen['url'] != self.last_url)
            try:
                r = await self.live_turn(screen) if self.live else await self.model(self.messages(screen, picture), tools=TOOLS, think=500 if not self.stale else 900, temperature=min(0.9, 0.4 + 0.1 * self.stale))
            except Interrupted:
                continue
            except Overflow:                                         # did not fit after all: summarise and ask again
                if not await self.compact():
                    raise EngineError('this step does not fit into the context of the model') from None
                continue
            self.last_url, self.private, self.show_picture, self.hints = screen['url'], screen.get('private', False), False, []
            after = await self.carry_out(r, screen)
            if after is None:
                return
            before = after
            if self.stale >= 6 and not (self.mic and self.mic.talking):      # first what the user says
                await self.rethink(after)
            await self.compact_if_full()

    async def carry_out(self, r, screen):
        """The call of this turn. In live mode up to `burst` calls (--burst) from one look at the screen: nothing is looked at in between,
        but the first one that fails or leads to another page ends it. Returns the screen after it, or None when the task has ended."""
        most = getattr(self.engine, 'burst', 1) if self.live else 1
        calls, acted, stop = r['calls'] or [None], False, ''
        self.answers = {}                                            # live: what every call gets as its result
        for n, call in enumerate(calls if self.live else calls[:1]):
            if stop or n >= most:
                self.answers[call['id']] = f'Not done: {stop or f"at most {most} at once"}. Look at the screen now.'
                continue
            self.step += 1
            self.since_step += 1
            if not call or call['name'] not in NEEDED or call['args'] is None:
                self.hints.append('Your last reply was not a valid tool call. Give every call all its parameters.')
                self.log(kind='invalid', raw=str(r)[:500])
                self.stale += 1
                stop = 'the call before it was not valid'
                if call:
                    self.answers[call['id']] = 'ERROR: not a valid call'
                if self.stale > 8:
                    await self.rethink(screen)
                continue
            name, args = call['name'], call['args']
            if name == 'done' and (self.inbox or acted or self.mic and self.mic.talking):             # decided before the model could hear the user, or see what its last action did
                stop = 'the user said something at the same moment' if self.inbox or self.mic and self.mic.talking else 'first see what your last action did'
                result = self.answers[call['id']] = f'Not ended yet: {stop}.'
                self.history.append({'name': name, 'args': args, 'result': result, 'step': self.step})
                continue
            if name == 'done':
                self.end(args)
                return None
            follows = name in IN_BURST and n + 1 < min(most, len(calls))
            self.emit('action', name=name, args=args, step=self.step)
            self.surface.hurry = self.engine.burst_delay if follows else None
            try:
                result, ok = await self.act(name, args, screen)
            finally:
                self.browser.hurry = self.desktop.hurry = None
            acted = acted or name not in QUIET
            stop = await self.interrupted(name, ok) if n + 1 < len(calls) else ''
            if not follows or stop:                                  # the last one: now look
                if follows and ok and name not in QUIET:
                    await self.surface.settle()
                after = await self.look() if acted else screen
                result = self.judge(name, args, screen, after, result, ok)
                self.lost = self.lost or not ok
                screen = after
            self.answers[call['id']] = result
            self.history.append({'name': name, 'args': args, 'result': result, 'step': self.step})
            self.log(kind='action', name=name, args=args, result=result, think=r['think'][:1500], url=screen['url'], context=self.engine.used)
            self.emit('result', text=result, ok=ok)
            self.save()
        return screen

    async def interrupted(self, name, ok):
        """Why the next action of a burst must not follow, or ''."""
        if not ok:
            return 'the action before it failed'
        if self.inbox or self.mic and self.mic.talking:
            return 'the user said something'
        if name not in IN_BURST:
            return 'the screen has changed'
        try:
            return '' if name in QUIET or await self.surface.same_page() else 'another page or window has come up'
        except ToolError:
            return 'the screen has changed'

    def hear(self, text):
        self.extra.append(text)
        self.history.append({'user': text})
        self.typed += self.live
        self.hints.append(f'The user just wrote: "{text}". ' + ('Call heard now, before any other action.' if self.live else 'Take it into account now. Change the plan with replan if needed.'))
        self.stale = 0

    async def look(self):
        try:
            return await self.surface.look()
        except ToolError as e:
            if self.surface is self.browser and not self.browser.is_open:
                page = f' The page was {self.last_url}' if (self.last_url or '').startswith('http') else ''
                self.hints.append(f'The browser was closed.{page} Open it again only if the task still needs it.')
                self.surface = self.nothing
                return await self.surface.look()
            if self.surface is self.browser:                         # the page crashed: load it again
                self.hints.append(f'The page had a problem ({short(e, 100)}) and was loaded again.')
                if (self.last_url or '').startswith('http'):
                    with contextlib.suppress(ToolError):
                        await self.browser.open_url(self.last_url, self.private)
                return await self.browser.look()
            self.hints.append(f'The app could not be read: {e}')
            return {'head': 'DESKTOP: no readable window', 'text': '', 'url': 'app:none', 'visual': False, 'b64': None, 'thumb': None}

    # ── tools ──
    async def act(self, name, args, screen):
        key = self.key(name, args)
        missing = [p for p in NEEDED[name]['required'] if p not in args and p != 'why']
        if missing:
            return f'ERROR: missing {", ".join(missing)}', False
        if self.dead.get((screen['url'], screen['text'], key), 0) >= 2:
            return 'BLOCKED: this exact action already did nothing twice on this screen. Do something different.', False
        try:
            return await getattr(self, 'do_' + name)(args), True
        except ToolError as e:
            return f'ERROR: {e}', False
        except (ValueError, TypeError, KeyError) as e:
            return f'ERROR: wrong parameters ({e})', False

    @staticmethod
    def key(name, args):
        return name + json.dumps({k: v for k, v in args.items() if k != 'why'}, sort_keys=True, ensure_ascii=False)

    def judge(self, name, args, before, after, result, ok):
        """Adds what the action changed, and notices going nowhere."""
        events = self.surface.take_events()
        if events:
            result += '. ' + '; '.join(dict.fromkeys(events))
        if name in ('heard', 'note', 'replan', 'write_file', 'read_file', 'list_windows'):
            self.stale += 1 if self.history and self.history[-1].get('name') == name and name != 'write_file' else 0
            return result
        if name == 'step_done':
            return result
        change = picture_change(before['thumb'], after['thumb'])
        same = before['url'] == after['url'] and before['text'] == after['text'] and change < 0.004
        if ok and name in ON_SCREEN and same:
            k = (before['url'], before['text'], self.key(name, args))
            self.dead[k] = self.dead.get(k, 0) + 1
            result += '. Nothing on the screen changed' + (' so far. If it may need a moment, call wait instead of repeating it' if self.live else '')
            self.show_picture = True
        elif ok and name in ON_SCREEN and before['url'] != after['url']:
            result += f'. Now on {after["head"].splitlines()[0]}'
        # New screens are progress. Coming back to the same few screens again and again is not.
        state = hash((after['url'], after['text'], after['thumb'].resize((16, 10)).tobytes() if after['thumb'] and after['visual'] else 0))
        seen = self.states[state] = self.states.get(state, 0) + 1
        if not ok or (same and name != 'read_page') or seen > 3:
            self.stale += 1
            if self.stale == 3:
                self.hints.append('The last actions did not bring you forward. Stop and think about why, then try a clearly different way.')
        else:
            self.stale = max(0, self.stale - 1) if seen > 1 else 0
        if self.since_step and self.since_step % 25 == 0:
            self.hints.append(f'You have spent {self.since_step} actions on the current step. If the task is finished, call done; if only this step is, step_done. If it does not work, replan.')
        return result

    async def rethink(self, screen):
        """A fresh look at the problem, without the history that led into it."""
        self.rethinks += 1
        self.stale = 0
        self.emit('status', text='stuck, looking for another way')
        if self.rethinks > 3:
            self.rethinks = 0
            tried = '; '.join(short(h.get('result', ''), 80) for h in self.history[-4:])
            answer = await self.ask(f'I have tried several ways and cannot get past this: {self.next_step()}\nLast attempts: {tried}\nHow should I go on?')
            return self.hear(answer)
        if self.live:                                                # in the running session: it goes on hearing the user
            self.dead.clear()
            self.states.clear()
            self.hints.append('You are stuck: your last actions did not bring you further. Find a clearly different way that keeps to everything the user has said (another control, another page or site, the keyboard, another tool), and call replan with the remaining steps. If nothing is left that you may do, or the goal is already reached, the only step is to call done and say so.')
            self.must = 'replan'
            return
        r = await self.engine.ask_json(f"""An agent is stuck. Find a different way to reach the goal.
Request: {self.request()}
Plan:\n{self.plan_text()}
Notes: {'; '.join(self.notes) or 'none'}
Last actions:\n{self.actions(15)}
Current screen:\n{screen['head']}\n{screen['text'][:3000]}

Say what the problem is, a clearly different approach (another control, another page or site, the keyboard, another tool), and the remaining steps. If the screen shows that the goal is already reached, the only step is to call done.""", RETHINK, image=screen['b64'], think=900)
        self.dead.clear()
        self.states.clear()
        if r:
            self.plan = [s for s in self.plan if s['done']] + [{'text': s, 'done': False} for s in r['steps']]
            self.history.append({'user': f'(from your own review) Problem: {r["problem"]} New approach: {r["new_approach"]}'})
            self.log(kind='rethink', **r)
            self.emit('rethink', text=r['new_approach'])
            self.emit('plan')

    def next_step(self):
        return next((s['text'] for s in self.plan if not s['done']), self.goal)

    def actions(self, n):
        return '\n'.join(f'- user said: {h["user"]}' if 'user' in h else f'- {h["name"]} {short(json.dumps({k: v for k, v in h["args"].items() if k != "why"}, ensure_ascii=False), 160)} -> {short(h["result"], 260)}' for h in self.history[-n:])

    def end(self, args):
        """The model decides when a task is finished. Its word ends it."""
        self.status, result = 'done', str(args.get('result') or '')
        for s in self.plan:
            s['done'] = True
        self.past.append([self.goal, result])
        self.save()
        self.log(kind='end', evidence=args.get('evidence'), result=result)
        self.emit('plan')
        self.emit('answer', text=result)

    async def compact(self, focus=''):
        """Replaces old history with a summary (compaction.py). Plan and notes are kept outside of it and lose nothing."""
        window = getattr(self.engine, 'context', CONTEXT)
        parts = compaction.prepare(self.history, self.engine.used, window)
        if not parts:
            return False
        self.emit('status', text='summarising earlier steps')
        async def complete(system, prompt, limit):
            think = 1000 if self.engine.thinking else 0
            await self.engine.ensure(lambda s: self.emit('status', text=s))
            r = await self.engine.chat([{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}], think=think, max_tokens=limit + think, temperature=0.2)
            if r.get('finish') == 'length':
                raise ValueError('the summary was cut off')
            return r['text']
        before, used = len(self.history), self.engine.used
        context = [f'The task, kept word for word beside the summary: {self.request()}', 'Notes, kept beside the summary: ' + ('; '.join(self.notes) or 'none')]
        self.digest = await compaction.compact(complete, parts, window, self.digest, FOCUS + (f' The user asks to pay attention to: {focus}' if focus else ''), context)
        self.history = parts[2]
        if self.live:                                                # the next action opens a fresh session with the summary
            await self.engine.end()
        self.log(kind='compact', digest=self.digest, used=used, entries=before, kept=len(self.history))
        self.save()
        return True

    async def compact_if_full(self):
        used, window = max(self.engine.used, sum(map(compaction.tokens, self.history))), getattr(self.engine, 'context', CONTEXT)
        asked, self.compacting = self.compacting, None
        if asked is not None or compaction.should_compact(used, window):
            await self.try_compact(asked)

    async def try_compact(self, asked=None):
        """asked: the focus the user gave with /compact, None when the context is full."""
        before = len(self.history)
        try:
            done = await self.compact(asked or '')
            if asked is not None:
                self.emit('compacted', text=f'Compacted: the {before - len(self.history)} oldest of {before} entries are now a summary.' if done else 'Nothing to compact yet: there are only recent steps, and those are kept.')
        except (EngineError, ValueError, OSError, httpx.HTTPError, asyncio.TimeoutError, WebSocketException) as e:    # there is still room for the next answer; tried again after the next step
            self.log(kind='compact', error=repr(e))
            if asked is None:
                self.emit('status', text='could not summarise the earlier steps, trying again after the next one')
            else:
                self.emit('compacted', text='The earlier steps could not be summarised. Nothing was lost; try /compact again.')

    # Each do_* returns a short result for the history, or raises ToolError.
    def place(self, front):
        """Foreground or background, from the next action on."""
        self.front = self.desktop.real = front

    async def enter(self, surface, new=False):
        """Goes on in the browser or in an app. In the foreground the browser comes up once; apps come up with every action."""
        if self.front and surface is self.browser and (new or self.surface is not surface):
            await surface.show()
        self.surface = surface

    def web(self):
        """For what needs the browser: it does not open by the way, only when the model decides that (open_url, open_app "Chrome")."""
        if not self.browser.is_open:
            raise ToolError('the browser is not open. Only if the task needs a website, open it first with open_app "Chrome", or open_url with an address you know')
        self.surface = self.browser

    async def do_search_web(self, a):
        self.web()
        return await self.browser.search(str(a['query']), bool(a.get('incognito')))

    async def do_open_url(self, a):
        r = await self.browser.open_url(str(a['url']), bool(a.get('incognito')))
        await self.enter(self.browser, new=bool(a.get('incognito')))
        return r

    async def allow(self, label, words):
        """Asks the user before something that cannot be undone and that the request does not cover."""
        for name, control, covered, what in RISKY:
            if name in self.rules.ask and control.search(words) and not covered.search(self.request()):
                answer = await self.ask(f'This {what}, and you did not ask for it directly: {label}\nAllow it? (yes / no)', 'confirm')
                if not re.match(r'\s*(y|yes|ok|okay|sure|allow|go ahead)\b', answer, re.I):
                    raise ToolError(f'the user did not allow this and said: "{answer}"')

    async def do_click(self, a):
        p = await self.surface.find(int(a['id']))
        words = re.sub(r'^.*?"', '', p['label']).split('"')[0]
        if p['kind'] in ('button', 'submit', 'menuitem', 'clickable') or RISKY[0][1].search(words):
            await self.allow(p['label'], words)
        return await self.visible(lambda: self.surface.click(int(a['id']), bool(a.get('double')), bool(a.get('right'))))

    async def do_click_at(self, a):
        await self.allow(f'click at {a["x"]},{a["y"]}: {a.get("why", "")}', str(a.get('why', '')))
        return await self.visible(lambda: self.surface.click_at(int(a['x']), int(a['y']), bool(a.get('double'))))

    async def do_drag(self, a):
        points = [(int(x), int(y)) for x, y in a['points']][:40]
        if len(points) < 2:
            raise ToolError('drag needs at least two points')
        return await self.visible(lambda: self.surface.drag(points))

    async def visible(self, act):
        """Some apps take clicks and strokes only where their window can be seen. Then the user decides."""
        try:
            return await act()
        except ToolError as e:
            if not str(e).startswith('covered'):
                raise
        if 'raising windows' in self.rules.ask:
            await self.may_raise()
        await self.surface.lift()
        return await act()

    async def may_raise(self):
        answer = await self.ask('This app only takes drawing and clicks like this while its window is visible, and one of your windows covers it. May I bring it up for a moment for each of them? '
                                'It goes back behind right away, and your mouse and keyboard stay yours. (yes / no)', 'confirm')
        if not re.match(r'\s*(y|yes|ok|okay|sure|allow|go ahead)\b', answer, re.I):
            raise ToolError(f'the window has to stay behind, so this spot cannot be used. The user said: "{answer}"')

    async def do_type_text(self, a):
        p = await self.surface.find(int(a['id']))
        if a.get('submit') and MESSAGE_FIELD.search(p['label']):
            await self.allow(f'send "{short(a["text"], 200)}" in {p["label"]}', 'send')
        return await self.surface.type(int(a['id']), str(a['text']), bool(a.get('submit')), bool(a.get('append')))

    async def do_press_keys(self, a):
        keys = a['keys'] if isinstance(a['keys'], list) else re.split(r'[\s,]+', str(a['keys']).strip())
        keys = [str(k) for k in keys][:10]
        if any(WIN_KEY.search(k) for k in keys):                     # goes to Windows itself, not to an app
            if 'command windows' in self.rules.never:
                raise ToolError('the Windows key can start any command, and your rules do not allow that. To start an app call open_app with its name, also a name like calc.exe')
            if not self.front:
                raise ToolError('the Windows key works only in the foreground, which the user can turn on with /windows foreground. To start an app call open_app with its name')
            self.surface = self.desktop
        text, dead = await self.surface.press(keys)
        # The model loses count in games, so the count is part of the result.
        self.presses += len(keys) - len(dead)
        return text + (f'. No effect from: {", ".join(dead)}' if dead else '') + f'. Key presses {"" if self.live else "with an effect "}so far: {self.presses}'

    async def do_choose_option(self, a):
        if self.surface is not self.browser:
            raise ToolError('only for web pages; click the list and then the option')
        return await self.browser.choose(int(a['id']), str(a['option']))

    async def do_scroll(self, a):
        return await self.surface.scroll(a['direction'], min(10, max(0.2, float(a.get('pages') or 1))))

    async def do_go_back(self, a):
        self.web()
        return await self.browser.back()

    async def do_switch_tab(self, a):
        self.web()
        return await self.browser.tab(int(a['number']), bool(a.get('close')))

    async def do_answer_dialog(self, a):
        if self.browser.dialog and self.browser.dialog['type'] == 'confirm' and a['accept']:
            await self.allow(f'"{self.browser.dialog["message"]}"', self.browser.dialog['message'])
        return await self.browser.answer_dialog(bool(a['accept']), str(a.get('text') or ''))

    async def do_read_page(self, a):
        text = await self.surface.read()
        size, part, find = 7000, max(1, int(a.get('part') or 1)), str(a.get('find') or '').strip()
        if find:
            lines, words = text.split('\n'), [w for w in re.findall(r'\w+', find.lower()) if len(w) > 2 or w.isdigit()]
            score = [sum(w in l.lower() for w in words) for l in lines]
            best = sorted((i for i, s in enumerate(score) if s and s >= max(score) * 0.5), key=lambda i: -score[i])[:25]
            pick = sorted({j for i in best for j in range(max(0, i - 2), min(len(lines), i + 4))})
            if pick:
                return f'Parts of the page about "{find}":\n' + '\n'.join(short(lines[i], 600) for i in pick)[:size]
            return f'Nothing on the page matches "{find}". The page starts with:\n' + text[:1500]
        n = max(1, -(-len(text) // size))
        return f'Full page text, part {part} of {n}:\n' + text[(part - 1) * size:part * size]

    async def do_wait(self, a):
        if not a.get('seconds'):                                     # a turn without an action: it looks again when something has changed
            n = 1
            for h in reversed(self.history):
                if h.get('name') != 'wait':
                    break
                n += 1
            pause = asyncio.ensure_future(self.surface.pause(n))
            while not pause.done() and not self.inbox and not (self.mic and self.mic.talking):
                await asyncio.wait({pause}, timeout=0.2)
            if not pause.done():
                pause.cancel()
                return 'the user said something'
            await pause
            return 'waited'
        s = min(60, max(1, int(a['seconds'])))
        for _ in range(s * 5):
            await asyncio.sleep(0.2)
            if self.inbox or self.mic and self.mic.talking:
                break
        return f'waited {s} s'

    async def do_open_app(self, a):
        if re.fullmatch(r'\s*((google )?chrome|(the |your |web )*browser)\s*', str(a['name']), re.I):      # the agent's own, never the user's
            await self.browser.start()
            await self.enter(self.browser)
            return 'opened your browser'
        await self.private_app(str(a['name']))
        r = await self.desktop.open_app(str(a['name']))
        self.surface = self.desktop
        return r

    async def private_app(self, name):
        if 'private apps' in self.rules.ask and PRIVATE_APPS.search(name) and not PRIVATE_APPS.search(self.request()):
            answer = await self.ask(f'May I open {name}? You did not mention it. (yes / no)', 'confirm')
            if not re.match(r'\s*(y|yes|ok|okay|sure|go ahead)\b', answer, re.I):
                raise ToolError(f'the user said no: "{answer}"')

    async def do_list_windows(self, a):
        return 'Open windows:\n' + ('\n'.join(await self.windows()) or 'none')

    async def do_use_window(self, a):
        n = int(a['number'])
        rows = await self.windows()                                  # only what is still open: a closed window must not lead to another one of the same app
        if n not in self.open:
            raise ToolError(f'there is no open window [{n}]. Open windows:\n' + ('\n'.join(rows) or 'none'))
        w = self.open[n]
        await self.private_app(f'{w["app"]}: "{short(w["title"], 80)}"')
        r = await self.desktop.use_window(w)
        self.surface = self.desktop
        return r

    async def do_use_real_mouse(self, a):
        if self.surface is not self.desktop:
            raise ToolError('only for Windows apps')
        if self.desktop.real:
            raise ToolError('you already use the real mouse and keyboard')
        if 'real mouse' not in self.rules.ask:
            self.desktop.real = True
            return 'the real mouse and keyboard are now used'
        answer = await self.ask(f'This app does not react to background input ({a.get("why", "")}). May I use your real mouse and keyboard for it? I will wait whenever you use another window. (yes / no)', 'confirm')
        if not re.match(r'\s*(y|yes|ok|okay|sure|go ahead)\b', answer, re.I):
            raise ToolError(f'the user said no: "{answer}". Find another way')
        self.desktop.real = True
        return 'the real mouse and keyboard are now used'

    async def do_use_browser(self, a):
        if not self.browser.is_open:
            self.web()                                               # says what to do instead
        await self.enter(self.browser)
        return 'the browser is shown'

    async def do_heard(self, a):
        text = str(a['text']).strip()
        kind, reply, typed, self.typed = str(a.get('kind') or 'order'), str(a.get('reply') or '').strip(), self.typed, 0
        if kind == 'question' and not reply:
            self.typed = typed
            raise ToolError('give your answer in reply')
        if self.mic:
            self.mic.spoke = 0
        if kind == 'stop' or STOP.match(text):
            self.stop()
            await asyncio.sleep(0)                                   # ends here, before anything else is done
            return 'stopping'
        if kind in ('not_to_me', 'unfinished') and not typed:
            return 'Go on with the task'
        if reply:
            self.emit('said', text=reply)
        if kind == 'question' and typed == 1 and self.extra:         # answered: nothing to keep in mind for the rest of the task
            self.extra.pop()
        if not typed and text and text not in [h.get('user') for h in self.history[-3:]]:      # typed messages were kept when they came in, and it may hear the same words twice
            self.history.append({'user': text})
            if kind != 'question':
                self.extra.append(text)
        self.stale, changed = 0, False
        if isinstance(a.get('steps'), list) and a['steps']:
            await self.do_replan(a)
            changed = True
        if str(a.get('finished_when') or '').strip():
            self.done_when, changed = str(a['finished_when']).strip(), True
        return 'the plan has changed' if changed else 'noted. Go on with the task'

    async def do_note(self, a):
        t = str(a['text']).strip()
        if t in self.notes:
            raise ToolError('this is already in the notes')
        self.notes.append(t)
        while len(self.notes) > 60 or sum(map(len, self.notes)) > 12000:
            with open(self.workspace_file('old-notes.txt'), 'a', encoding='utf-8') as f:
                f.write(self.notes.pop(0) + '\n')
        self.emit('note', text=t)
        return 'saved'

    async def do_step_done(self, a):
        i = int(a['step'])
        if not 1 <= i <= len(self.plan):
            raise ToolError(f'the plan has steps 1 to {len(self.plan)}')
        if self.plan[i - 1]['done']:
            raise ToolError(f'step {i} is already marked as done. Work on: {self.next_step()}')
        for s in self.plan[:i]:
            s['done'] = True
        self.plan[i - 1]['result'] = str(a['result'])
        self.since_step = self.stale = self.rethinks = 0
        self.emit('plan')
        left = [s for s in self.plan if not s['done']]
        return f'step {i} done. ' + (f'Next: {left[0]["text"]}' if left else f'All steps are done. Finished when: {self.done_when}. If that is so, call done.')

    async def do_replan(self, a):
        self.plan = [s for s in self.plan if s['done']] + [{'text': str(s), 'done': False} for s in a['steps']]
        self.since_step = 0
        self.emit('plan')
        return 'plan updated'

    def workspace_file(self, name):
        self.workspace.mkdir(parents=True, exist_ok=True)
        name, inside = str(name).strip().replace('\\', '/'), 'other folders' in self.rules.never
        p = (self.workspace / (name.lstrip('/') if inside else name)).resolve()
        if inside and not p.is_relative_to(self.workspace.resolve()) or p.is_dir():
            raise ToolError('files can only be in the work folder; give a plain file name' if inside else 'this is a folder; give a file name')
        if p == self.rules.file:                                     # a web page must not talk the agent out of its rules
            raise ToolError('the rules of the agent are changed only by the user')
        if 'programs' in self.rules.never and p.suffix.lower() in ('.exe', '.bat', '.cmd', '.ps1', '.vbs', '.js', '.lnk', '.reg', '.hta', '.scr', '.msi'):
            raise ToolError('programs and scripts cannot be written')
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    async def do_write_file(self, a):
        p, text = self.workspace_file(a['name']), str(a['text'])
        with open(p, 'a' if a.get('append') else 'w', encoding='utf-8') as f:
            f.write(text + ('\n' if a.get('append') and not text.endswith('\n') else ''))
        return f'saved {p.relative_to(self.workspace.resolve()) if p.is_relative_to(self.workspace.resolve()) else p} ({p.stat().st_size} bytes)'

    async def do_read_file(self, a):
        p = self.workspace_file(a['name'])
        if not p.exists():
            raise ToolError('no such file. Files: ' + (', '.join(str(f.relative_to(self.workspace)) for f in list(self.workspace.rglob('*'))[:40] if f.is_file()) or 'none'))
        return p.read_text(encoding='utf-8', errors='replace')[:8000]

    async def do_ask_user(self, a):
        answer = await self.ask(str(a['question']))
        self.extra.append(f'(asked: {short(a["question"], 120)}) {answer}')
        return f'The user answered: {answer}'

    async def close(self):
        ear = self.ear
        self.voice(False)
        if ear:
            await asyncio.gather(ear, return_exceptions=True)        # its session ends, and the server deletes its recordings
        self.stop()
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)
        await asyncio.gather(self.browser.close(), self.desktop.close(), self.engine.stop(), return_exceptions=True)
