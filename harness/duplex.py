"""The model's live (full duplex) mode: one beat after another, each with the current screen. See harness/bench for how it compares with turns."""
import asyncio, base64, io, json, time
import websockets
from PIL import Image
from . import compaction
from .server import EngineError, Server
from .view import HOW, View

SILENCE = base64.b64encode(bytes(64000)).decode()                    # one second, 16 kHz float


class Live:
    """One live session with a Server. beat() sends a screen and yields what the model did in that beat."""
    PATIENCE = 60                                                    # seconds without a word from the server
    FREE = 15                                                        # seconds until an ended session is surely gone

    def __init__(self, server): self.e, self.n, self.used, self.ws = server, 0, 0, None

    async def open(self, system, tools, budget=45, greedy=False, mode='omni'):
        """The server has room for one session and needs a moment to free the last one, so this waits for it."""
        end = time.time() + self.FREE
        while True:
            try:
                return await self._open(system, tools, budget, greedy, mode)
            except EngineError as e:
                await self.ws.close()
                if 'session_limit_reached' not in str(e) or time.time() > end:
                    raise
            await asyncio.sleep(0.25)

    async def _open(self, system, tools, budget, greedy, mode):
        self.ws = await websockets.connect('ws' + self.e.url.removeprefix('http') + '/backend', max_size=2**26, max_queue=None, proxy=None, additional_headers=self.e.headers)
        await self.send({'type': 'session.init', 'payload': {
            'protocol_version': '5', 'input_mode': mode, 'mode': 'full_duplex', 'fc_duplex': True, 'generate_audio': False, 'use_tts': False,
            'system': {'segments': [{'kind': 'text', 'text': system}], 'tools': tools},
            'config': {'decoding_policy': 'constrained_decoding', 'decode_mode': 'greedy' if greedy else 'sampling', 'unit_policy': {'non_spoken_budgets_while_listening': [budget], 'non_spoken_budgets_while_speaking': [budget]}}}})
        while (m := await self.get())['type'] != 'session.created': pass
        return m

    async def send(self, m): await self.ws.send(json.dumps(m))

    async def get(self):
        m = json.loads(await asyncio.wait_for(self.ws.recv(), self.PATIENCE))
        if m['type'] in ('session.closed', 'error'): raise EngineError(f'live session ended: {json.dumps(m)[:300]}')
        return m

    async def say(self, text): await self.send({'type': 'standalone_event', 'content': text, 'event_id': f'typed-{self.n}'})
    async def result(self, call_id, text): await self.send({'type': 'tool_result', 'tool_call_id': call_id, 'content': text})

    async def beat(self, picture, require=0, calls=1, tiles=1, audio=None, silent=False, tool=''):
        """calls: how many the model may make at most. It can always make fewer. tiles: the picture is cut into so many at most, for more detail.
        audio: a second of sound, else silence. No picture: only in a session with mode 'audio'.
        silent: it says nothing aloud, but hears and acts. tool: it has to call this one now."""
        self.n += 1
        await self.send({'type': 'input.append', 'input': {'input_id': f'u{self.n}', 'audio_base64': audio or SILENCE, 'sample_rate': 16000, 'video_frames': [picture] if picture else [], 'max_slice_nums': tiles, 'hints': {'require_action': require, 'max_calls': calls, 'single_call': calls == 1, 'force_listen': silent, 'require_tool': tool}}})
        while True:
            m = await self.get()
            self.used = (m.get('metrics') or m).get('kv_cache_length') or self.used
            yield m
            if m['type'] == 'response.unit.committed': return

    @property
    def alive(self): return self.ws.state is websockets.State.OPEN

    async def close(self):
        if self.ws:
            await self.ws.close()


async def ask(engine, prompt, schema, picture=None, budget=700, thinking=True, tiles=1):
    """One question with a structured answer, in a short session of its own."""
    s = Live(engine)
    await s.open(f'Read the message, look at the picture if it matters, {"think briefly, " if thinking else ""}then call answer once.', [{'type': 'function', 'function': {'name': 'answer', 'description': 'Gives your answer.', 'parameters': schema}}], budget)
    try:
        await s.say(prompt)
        for i in range(3):
            async for m in s.beat(picture or BLANK, 1 if thinking and i < 2 else 2, tiles=tiles if picture else 1):
                if m['type'] == 'response.tool_call.done' and isinstance((m.get('call') or {}).get('arguments'), dict):
                    return m['call']['arguments']
    finally:
        await s.close()


def _blank():
    b = io.BytesIO(); Image.new('RGB', (448, 448), 'white').save(b, 'JPEG')
    return base64.b64encode(b.getvalue()).decode()


BLANK = _blank()


CONTEXT = 32768                                                      # tokens, when the server does not say how many it has
RULES = """

This is a live session. Every beat shows the current screen, and in every beat you do the one next action. You see what it did before the next beat.
"""
MANY = '''

This is a live session. Every beat shows the current screen, and in every beat you act with up to {} tool calls. They run in the order you make them, before you see the screen again. When you already know the next actions from this screen, make all of these calls in this beat instead of one per beat. Make a single call when you must see what it does before you can choose the next one, such as opening a page or a menu. Never guess what is not on the screen yet. You see what the calls did in the next beat.
'''
THINK = 'Before each action think in one short sentence: what does the screen show, and is "Finished when" reached? If it is, call done and do nothing more.'
THINK_MANY = 'Before you act think in one short sentence: is "Finished when" reached, and which next actions are already clear from this screen? If it is reached, call done and do nothing more. If not, call all of those actions now, up to {}.'
NO_THINK = 'Act at once. If the screen shows that "Finished when" is reached, the action is done.'

VOICE = '''

The user can speak to you live, or write, at any time, also while you work. When they have finished telling or asking you something, call heard and answer them in its reply. Until then go on working.
'''
SPOKE = 'The user has just stopped speaking. Call heard now, before any other action.'
FRESH = 30000                                                        # tokens after which a session is opened again when a task has ended


class LiveEngine:
    """Same use as engine.Engine, but the actions come out of one running live session."""
    live = True
    thinking = True                                                  # False: it acts at once in every beat (--no-think, /think off)
    delay = None                                                     # seconds between an action and the next look; None: until the page reacts (--delay, /delay)
    frames = 'compressed'                                            # 'hd': detailed pictures, slower (--frames, /frames)
    burst, burst_delay = 1, 0.2                                      # the most actions from one look at the screen, and the seconds between them (--burst, --burst-delay, /burst)
    mic = None                                                       # a voice.Mic while the user can speak to it (/voice)
    def __init__(self, url=None, key=None, args=(), env=None):
        self.server, self.context = Server('live', url, key, args, env), CONTEXT
        self.session = self.setup = None
        self.view = View()                                           # the screen as this session knows it
        self.open_calls = []                                         # calls that have no result yet
        self.making = None                                           # a session that is being opened
        self.turn = asyncio.Lock()                                   # listening and acting take turns in the one session
        self.last, self.beats, self.opened = {}, 0, 0

    @property
    def used(self): return self.session.used if self.session else 0

    @property
    def cold(self): return self.server.alive and (not self.session or not self.session.alive or self.used > FRESH)

    @property
    def tiles(self): return 4 if self.frames == 'hd' else 1          # one tile is about 530 x 370 pixels, four show nearly all of a 1120 pixel screenshot

    async def ensure(self, status=lambda s: None):
        if not self.server.alive:
            await self.server.ensure(status)
            self.context = self.server.info.get('n_ctx') or CONTEXT
            await self._warm(status)

    async def _warm(self, status):
        """The server loads the model for the first session. Done here, so that the first action does not wait for it."""
        status('loading the live model')
        s = Live(self.server)
        s.PATIENCE = Server.LOAD
        try:
            await s.open('Wait.', [])
            await s.close()
            await asyncio.sleep(0.2)
        except websockets.InvalidStatus as e:
            self.server.ready = False
            raise EngineError('the model server wants a key: --api-key KEY or HARNESS_API_KEY' if e.response.status_code == 401 else f'the live server refused the connection ({e.response.status_code})')
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException, EngineError) as e:
            self.server.ready = False
            raise EngineError(f'the live server did not open a session: {e!r}')

    async def stop(self):
        await self.end()
        await self.server.stop()

    async def end(self):
        """Ends the live session. The next act() opens a fresh one from the saved state."""
        making, self.making = self.making, None
        if making:
            making.cancel()
            await asyncio.gather(making, return_exceptions=True)
        s, self.session, self.open_calls, self.view = self.session, None, [], View()
        if s:
            await s.close()
            await asyncio.sleep(0.2)                                 # the engine frees the session after the socket

    async def act(self, opening, tools, screen, picture, results=None, attention='', goal='', think=False, waiting=lambda: False, on_think=None, tool='', whole=False):
        """The next action, or up to `burst` of them. tool: the one it has to call now, such as heard for a typed message. whole: show it the whole screen again. opening() gives the system text for a new session: the task and everything known so far.
        results: what the last calls did, by their id."""
        async with self.turn:
            return await self._act(await self.ready(opening, tools), screen, picture, results or {}, attention, goal, think, waiting, on_think, tool, whole)

    async def _act(self, s, screen, picture, results, attention, goal, think, waiting, on_think, tool, whole):
        t0 = time.time()
        text = self.view.tell(screen, s.used, whole)
        if attention:
            text += '\n\nATTENTION\n' + attention
        if goal:
            text += '\n\n' + goal
        calls, self.open_calls = self.open_calls, []
        for n, id in enumerate(calls, 1):                            # every call gets its result, the last one together with the new screen
            await s.result(id, results.get(id, 'ok') + ('\n' + text if n == len(calls) else ''))
        if not calls:
            await s.say(text)
        out = {'think': '', 'text': '', 'calls': [], 'finish': None}
        try:
            i = late = 0
            while i < 24:
                mic = self.mic
                audio = await mic.second() if mic else None
                behind = bool(audio and mic.behind and late < 60)    # more was said while it was busy: hear all of it first
                speaks = bool(mic and mic.speaking)                 # then it may also just listen
                require = 0 if behind or speaks else 1 if self.thinking and i < (14 if think else 1) else 2
                take = bool(mic and mic.spoke and not behind)        # they have finished with this second: what did they mean, and was it for the agent?
                if take:
                    mic.spoke -= 1
                    await s.say(SPOKE)
                async for m in s.beat(picture or BLANK, require, calls=self.burst, tiles=self.tiles if picture else 1, audio=audio, silent=True, tool='heard' if take else tool):      # it answers in text, with heard
                    if m['type'] == 'response.think.delta':
                        t = ''.join(x.get('text', '') for x in m['steps']); out['think'] += t
                        on_think and on_think(t)
                    elif m['type'] == 'response.spoken.end' and m.get('reason') != 'listen':
                        out['text'] += m.get('full_text') or ''
                    elif m['type'] == 'response.tool_call.done':
                        c = m.get('call') or {}
                        self.open_calls.append(m['tool_call_id'])
                        out['calls'].append({'id': m['tool_call_id'], 'name': c.get('name', ''), 'args': c.get('arguments') if isinstance(c.get('arguments'), dict) else None})
                self.beats += 1
                late, i = late + behind, i + (not behind)
                if out['calls'] or waiting():
                    break
        except BaseException:                                        # cut off in the middle of a beat: this session cannot go on
            await asyncio.shield(self.end())
            raise
        self.last = {'beat_s': round(time.time() - t0, 2), 'beats': i + late}
        return out

    async def ready(self, opening, tools):
        """The session in which everything happens: it listens, takes in what the user wants, and works. Opening it takes seconds, so it is kept, also between tasks."""
        setup = (tools, self.thinking, self.burst)                             # a session keeps what it was opened with
        if self.session and (self.used > compaction.threshold(self.context) or setup != self.setup or not self.session.alive):
            await self.end()
        if not self.session:
            if not self.making:
                self.making = asyncio.ensure_future(self._make(opening(), tools, setup))
            try:
                await asyncio.shield(self.making)                    # who waited may be gone, the session is still needed
            finally:
                if self.making and self.making.done():
                    self.making = None
            return await self.ready(opening, tools)
        return self.session

    async def _make(self, text, tools, setup):
        s = Live(self.server)
        try:
            await s.open(text + (RULES if self.burst == 1 else MANY.format(self.burst)) + (NO_THINK if not self.thinking else THINK if self.burst == 1 else THINK_MANY.format(self.burst)) + VOICE + '\n' + HOW + '\n', tools, budget=max(400, min(1600, 160 * self.burst)))       # room for whole calls in one beat; the beat ends with the last one allowed
        except BaseException:
            await asyncio.shield(s.close())
            raise
        self.session, self.setup = s, setup
        self.opened += 1

    async def prepare(self, opening, tools):
        """Between tasks: has the session open before it is needed."""
        async with self.turn:
            if self.used > FRESH:                                    # what matters of the last tasks is in the opening
                await self.end()
            await self.ready(opening, tools)

    async def listen(self, opening, tools, about):
        """Between tasks, or while a question is open: hears the user until they have said something to the agent.
        about(): what the model should know then (awaited). Returns the arguments of its call of `heard`, or None when the microphone is gone."""
        async with self.turn:
            s, mic, cut = await self.ready(opening, tools), self.mic, False
            try:
                while True:
                    audio = await mic.second(wait=not mic.spoke)     # nothing to compute while nobody speaks
                    if not audio:
                        return None
                    take, calls, cut = bool(mic.spoke and not mic.behind), [], True
                    if take:
                        mic.spoke -= 1
                        await s.say(await about() + '\n\n' + SPOKE)
                    async for m in s.beat(BLANK, 0, audio=audio, silent=True, tool='heard' if take else ''):
                        if m['type'] == 'response.tool_call.done':
                            calls.append((m['tool_call_id'], m.get('call') or {}))
                    cut = False
                    for id, c in calls:
                        a = c.get('arguments')
                        if c.get('name') == 'heard' and isinstance(a, dict) and take:
                            mic.spoke = 0
                            self.open_calls.append(id)
                            return a
                        await s.result(id, 'Not done. First hear all of what the user wants.')
            except BaseException:
                if cut:                                              # in the middle of a beat
                    await asyncio.shield(self.end())
                raise

    async def ask_json(self, prompt, schema, image=None, think=500, **kw):
        await self.end()                                             # the server has one session at a time
        try:
            return await ask(self.server, prompt, schema, image, max(200, think), self.thinking, self.tiles)
        finally:
            await asyncio.sleep(0.2)

    async def chat(self, messages, max_tokens=900, **kw):
        """Plain text, used for summaries."""
        r = await self.ask_json('\n\n'.join(m['content'] for m in messages), {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}, think=max_tokens)
        return {'think': '', 'text': (r or {}).get('text', ''), 'calls': []}
