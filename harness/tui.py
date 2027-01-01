"""The chat window in the terminal. It shows what the agent emits and passes on what the user types.

Everything the agent emits goes into a list that is drawn 15 times a second. That keeps fast streaming cheap, keeps the
order, works before the window is up, and a drawing problem can never break the agent's own work.
"""
import asyncio, ctypes, math, re, time
from collections import deque
from markdown_it import MarkdownIt
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Markdown, Static, TextArea
from .agent import STOP, short
from .engine import CONTEXT
from .options import burst, delay, frames, windows
from .voice import QUIET

TITLE = 'MiniCPM Agent'                                              # the desktop helper finds our own window by this title
MAX_ITEMS = 500
FG, DIM, FAINT, ACCENT, GREEN, YELLOW, RED = '#d8dae0', '#8d929c', '#5c616b', '#7aa2f7', '#8fbf7f', '#e0b050', '#e57373'
CONSOLE = Console(width=80)                                          # Rich wants one for wrapping; nothing is printed on it
WAVE = '▁▂▃▄▅▆▇█'
SPINNER = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'

HELP = """Type what you want done, in your own words. You can also type while the agent works.

/stop       stop the current task (or press Esc)
/new        forget this chat and start fresh
/resume     list unfinished tasks; /resume 2 goes on with number 2
/files      show the files the agent has made
/show       bring the window the agent works in to the front
/compact    summarise the older steps now to free context; /compact and a text says what to keep in detail
/think      turn thinking on or off; also /think on, /think off
/delay      live mode: seconds between an action and the next look, such as /delay 0.5; /delay auto
/burst      live mode: up to so many actions from one look, and the seconds between them, such as /burst 3 0.2
/frames     live mode: /frames hd for detailed pictures, /frames compressed for speed
/windows    where it works: /windows foreground (in front, with your mouse and keyboard) or /windows background
/voice      live mode: talk to it, on or off. A small level meter shows that the microphone is on
/quit       close (or press Ctrl+C twice)

Ctrl+T      show or hide the full thoughts
Ctrl+O      show or hide the full results
Up, Down    earlier messages
PgUp, PgDn  scroll; Ctrl+End jumps to the newest"""

# Terminal codes, other control characters, characters that reverse the text direction, and broken half characters.
CODES = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?|\x9b[0-?]*[ -/]*[@-~]|\x1b[ -/]*[0-~]?'
                   r'|[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]')


def clean(s):
    return CODES.sub('', str(s).replace('\r\n', '\n').replace('\r', '\n')).replace('\t', '    ')


def lines(text, width, first='', style=FG, limit=None):
    """Wraps text behind a prefix such as '● '. With a limit, the last line says how much is left out."""
    room = max(8, width - cell_len(first))
    out = list(Text(clean(text).strip('\n'), style=style).wrap(CONSOLE, room, overflow='fold')) or [Text()]
    if limit and len(out) > limit:
        more = f' … +{len(out) - limit} lines (Ctrl+O)'
        out = out[:limit]
        out[-1].truncate(max(1, room - len(more)))
        out[-1].append(more, FAINT)
    return [Text(first if i == 0 else ' ' * cell_len(first), style=style) + l for i, l in enumerate(out)]


# ── actions in plain words ── q puts a text in quotes and shortens it
LABELS = {
    'search_web': lambda a, q: f'Search {q(a["query"])}' + (' in incognito' if a.get('incognito') else ''),
    'open_url': lambda a, q: f'Open {a["url"]}' + (' in incognito' if a.get('incognito') else ''),
    'click': lambda a, q: ('Double-click' if a.get('double') else 'Right-click' if a.get('right') else 'Click') + f' [{a["id"]}]',
    'click_at': lambda a, q: ('Double-click' if a.get('double') else 'Click') + f' at {a["x"]}, {a["y"]}',
    'drag': lambda a, q: f'Drag from {a["points"][0][0]}, {a["points"][0][1]} to {a["points"][-1][0]}, {a["points"][-1][1]}' + (f' through {len(a["points"]) - 2} points' if len(a["points"]) > 2 else ''),
    'type_text': lambda a, q: (f'Add {q(a["text"])} to' if a.get('append') else f'Type {q(a["text"])} into') + f' [{a["id"]}]' + (' ⏎' if a.get('submit') else ''),
    'press_keys': lambda a, q: 'Press ' + (', '.join(map(str, a['keys'])) if isinstance(a['keys'], list) else str(a['keys'])),
    'choose_option': lambda a, q: f'Choose {q(a["option"])} in [{a["id"]}]',
    'scroll': lambda a, q: (f'Scroll to the {a["direction"]}' if a['direction'] in ('top', 'bottom') else f'Scroll {a["direction"]}') + (f', {a["pages"]} pages' if a.get('pages') not in (None, 1) else ''),
    'go_back': lambda a, q: 'Go back',
    'switch_tab': lambda a, q: ('Close' if a.get('close') else 'Switch to') + f' tab {a["number"]}',
    'answer_dialog': lambda a, q: ('Accept' if a['accept'] else 'Dismiss') + ' the message box' + (f' with {q(a["text"])}' if a.get('text') else ''),
    'read_page': lambda a, q: (f'Look for {q(a["find"])} on the page' if a.get('find') else 'Read the page') + (f', part {a["part"]}' if a.get('part') not in (None, 1) else ''),
    'wait': lambda a, q: f'Wait {a["seconds"]} s' if a.get('seconds') else 'Wait for the page',
    'open_app': lambda a, q: f'Open the app {a["name"]}',
    'list_windows': lambda a, q: 'List the open windows',
    'use_window': lambda a, q: f'Use the open window [{a["number"]}]',
    'use_real_mouse': lambda a, q: 'Ask to use your mouse and keyboard',
    'use_browser': lambda a, q: 'Go back to the browser',
    'heard': lambda a, q: f'Heard {q(a["text"])}',
    'note': lambda a, q: f'Note {q(a["text"])}',
    'step_done': lambda a, q: f'Step {a["step"]} is done: {q(a["result"])[1:-1]}',
    'replan': lambda a, q: 'Change the plan',
    'write_file': lambda a, q: ('Add to' if a.get('append') else 'Write') + f' the file {a["name"]}',
    'read_file': lambda a, q: f'Read the file {a["name"]}',
    'ask_user': lambda a, q: 'Ask you a question',
    'done': lambda a, q: 'Finish',
}


def describe(name, args, limit=60):
    """One action as (what, why)."""
    args = args if isinstance(args, dict) else {}
    try:
        what = LABELS[name](args, lambda s: f'"{short(s, limit)}"')
    except (KeyError, TypeError, ValueError):                        # a new tool, or parameters missing
        what = str(name).replace('_', ' ').capitalize() + ''.join(f' {k}={short(v, limit)}' for k, v in args.items() if k != 'why')
    return clean(re.sub(r'\s+', ' ', what)), '' if name == 'done' else clean(re.sub(r'\s+', ' ', str(args.get('why') or '')))


# ── what the chat is made of ──
class Block(Widget):
    """Text that is laid out again for each width. build() returns a list of lines."""
    wide = 0

    def __init__(self, build=None, **kw):
        super().__init__(**kw)
        if build:
            self.build = build

    def get_content_height(self, container, viewport, width):
        if width != self.wide:
            self.wide = width
            self._layout_cache.clear()                               # the lines were made for the old width
        return super().get_content_height(container, viewport, width)

    def render(self):
        return Text('\n').join(self.build(self.wide or self.content_size.width or 80))


class Line(Block):
    def __init__(self, text, first='', style=FG, limit=None, **kw):
        super().__init__(**kw)
        self.text, self.first, self.style_, self.limit = text, first, style, limit

    def build(self, width):
        return lines(self.text, width, self.first, self.style_, None if self.app.full else self.limit)


class Thought(Block):
    def __init__(self, t0):
        super().__init__(classes='gap')
        self.text, self.t0, self.took = '', t0, None

    def build(self, width):
        body = [l for l in lines(self.text.strip(), width, '  ', f'italic {DIM}') if l.plain.strip()]
        if self.took is None:
            return [Text('✻ Thinking…', DIM)] + (body if self.app.thoughts else body[-6:])
        head = Text(f'✻ Thought for {self.took:.1f}s', DIM)
        if self.app.thoughts:
            return [head] + body
        head.append(' · ' + short(clean(self.text), 300), f'italic {FAINT}')
        head.truncate(width, overflow='ellipsis')
        return [head]


class Action(Block):
    result, ok = None, True

    def __init__(self, name, args, **kw):
        super().__init__(**kw)
        self.name_, self.args = name, args

    def build(self, width):
        full = self.app.full
        what, why = describe(self.name_, self.args, 5000 if full else 60)
        color = ACCENT if self.result is None else FAINT if not self.result and self.name_ != 'done' else GREEN if self.ok else RED if str(self.result).startswith('ERROR') else YELLOW
        head = Text.assemble(('● ', color), (what, FG), (f'  ·  {why}' if why else '', DIM))
        if full:
            out = [Text('  ' if i else '') + l for i, l in enumerate(head.wrap(CONSOLE, max(8, width - 2), overflow='fold'))]
        else:
            head.truncate(width, overflow='ellipsis')
            out = [head]
        # Leave out what the user already sees or what is only meant for the model.
        text = '' if self.ok and self.name_ in ('note', 'ask_user') else re.sub(r'^(ERROR: |step \d+ done\. (All steps are done.*)?)', '', str(self.result or ''))
        if text:
            out += lines(text if full else re.sub(r'\n\s*\n+', '\n', text), width, '  └ ', DIM if self.ok else color, None if full else 3)
        return out


class Prompt(TextArea):
    """The input. Enter sends, Ctrl+J starts a new line, Up and Down at the edge bring back earlier messages."""
    BINDINGS = [Binding('ctrl+j,shift+enter', 'newline', show=False)]

    class Sent(Message):
        def __init__(self, text):
            super().__init__()
            self.text = text

    def __init__(self, **kw):
        super().__init__(compact=True, highlight_cursor_line=False, soft_wrap=True, show_line_numbers=False, **kw)
        self.past, self.at, self.draft = [], 0, ''

    async def _on_key(self, event):
        if event.key == 'enter':
            event.stop()
            event.prevent_default()
            text = self.text.strip()
            if text:
                if self.past[-1:] != [text]:
                    self.past.append(text)
                self.at = len(self.past)
                self.text = ''
                self.post_message(self.Sent(text))

    def action_newline(self):
        self.insert('\n')

    def recall(self, to):
        if not 0 <= to <= len(self.past):
            return
        if self.at == len(self.past):
            self.draft = self.text
        self.at = to
        self.text = self.past[to] if to < len(self.past) else self.draft
        self.move_cursor(self.document.end)

    def action_cursor_up(self, select=False):
        if not select and self.navigator.is_first_wrapped_line(self.cursor_location):
            self.recall(self.at - 1)
        else:
            super().action_cursor_up(select)

    def action_cursor_down(self, select=False):
        if not select and self.navigator.is_last_wrapped_line(self.cursor_location):
            self.recall(self.at + 1)
        else:
            super().action_cursor_down(select)


class Tui(App):
    TITLE = TITLE
    ENABLE_COMMAND_PALETTE = False
    CSS = f"""
    Screen {{ background: #101114; }}
    #chat {{ height: 1fr; padding: 0 2; scrollbar-size-vertical: 1; scrollbar-color: #34373f; scrollbar-color-hover: #4a4e58;
             scrollbar-color-active: #4a4e58; scrollbar-background: #101114; scrollbar-background-hover: #101114; scrollbar-background-active: #101114; }}
    Block {{ height: auto; }}
    .gap, .user, .question, .answer {{ margin-top: 1; }}
    .user {{ background: #1e2027; }}
    .question {{ border-left: thick {YELLOW}; padding: 0 1; background: #211e17; }}
    .answer {{ padding: 0 0 0 2; }}
    .answer > MarkdownBlock:last-child {{ margin-bottom: 0; }}
    .answer MarkdownH1, .answer MarkdownH2 {{ content-align: left middle; margin: 0 0 1 0; }}
    .answer MarkdownTableContent {{ keyline: none; grid-gutter: 0 2; }}
    .answer MarkdownTableContent > .cell, .answer MarkdownTableContent > .header {{ padding: 0; }}
    #plan {{ margin: 1 2 0 2; display: none; }}
    #box {{ height: auto; margin: 1 1 0 1; border: round #3a3e48; padding: 0 1; }}
    #box.waiting {{ border: round {YELLOW}; }}
    #mark {{ width: 2; color: {DIM}; }}
    #prompt {{ height: auto; max-height: 6; padding: 0; background: transparent; scrollbar-size-vertical: 1; }}
    #prompt .text-area--placeholder {{ color: {DIM}; }}
    #meter {{ width: 20; display: none; }}
    #bar {{ height: 1; margin: 0 2; }}
    """
    BINDINGS = [Binding(k, a, show=False, priority=True) for k, a in (
        ('ctrl+c', 'interrupt'), ('ctrl+q', 'quit'), ('escape', 'stop'), ('ctrl+t', 'thoughts'), ('ctrl+o', 'full'),
        ('pageup', 'page(-1)'), ('pagedown', 'page(1)'), ('ctrl+end', 'newest'))]

    def __init__(self, agent, own_title=False):
        super().__init__()
        self.register_theme(Theme('quiet', primary=ACCENT, warning=YELLOW, error=RED, success=GREEN, foreground=FG, background='#101114', surface='#101114', panel='#1e2027'))
        self.theme = 'quiet'
        self.agent, self.own_title = agent, own_title
        agent.emit = self.emit
        self.events, self.muted = [], False
        self.items = deque()                                         # the widgets in the chat, oldest first
        self.live = self.acting = None                               # the thought and the action in progress
        self.thoughts = self.full = False
        self.loading = self.job = None                               # the model being loaded; /new or /resume at work
        self.held, self.listed = [], []                              # texts to send after loading; sessions shown by /resume
        self.state, self.color, self.kind = 'Starting', DIM, 'ask'
        self.t0 = self.took = None
        self.ticks = self.quit_until = 0
        self.plan_shown = self.mode = None

    def compose(self):
        self.chat = VerticalScroll(id='chat', can_focus=False)
        self.plan = Block(self.draw_plan, id='plan')
        self.prompt = Prompt(id='prompt')
        self.meter = Block(self.draw_meter, id='meter')
        self.bar = Block(self.draw_bar, id='bar')
        yield self.chat
        yield self.plan
        with Horizontal(id='box'):
            yield Static('>', id='mark')
            yield self.prompt
            yield self.meter
        yield self.bar

    def on_mount(self):
        self.prompt.focus()
        self.chat.anchor()                                           # stays at the bottom until the user scrolls up
        self.add(Block(lambda w: [Text(TITLE, f'bold {FG}')] + lines('Runs on this PC. Say what you want done. /help shows the commands.', w, '', DIM), classes='gap'))
        self.loading = asyncio.create_task(self.load_model())
        self.tick()
        self.set_interval(1 / 15, self.tick)

    # ── from the agent ──
    def emit(self, kind, /, **d):
        if self.muted:
            return
        if kind == 'think' and self.events and self.events[-1][0] == 'think':
            self.events[-1][1]['text'] += str(d.get('text', ''))
        else:
            self.events.append((kind, d, time.monotonic()))

    def tick(self):
        self.ticks += 1
        if self.own_title and self.ticks % 15 == 1:                  # programs started by the agent can change it
            set_title()
        events, self.events = self.events, []
        if events:
            with self.batch_update():
                for kind, d, t in events:
                    self.show(kind, d, t)
                self.prune()
        if not self.holding:
            if self.held:
                texts, self.held = self.held, []
                for text in texts:
                    self.agent.say(text)
            elif self.agent.inbox and not self.agent.busy:           # came in too late for the task that just ended
                texts, self.agent.inbox[:] = list(self.agent.inbox), []
                self.agent.say('\n'.join(texts))
        self.agent.hark(not self.holding)
        self.refresh_frame()

    def refresh_frame(self):
        """Plan, input and status line."""
        busy, now = self.agent.busy, time.monotonic()
        if busy and self.t0 is None:
            self.t0 = now
        elif not busy and self.t0 is not None:
            self.took, self.t0 = now - self.t0, None
        plan = ([(s['text'], s['done']) for s in self.agent.plan], busy, self.size.height)
        if plan != self.plan_shown:
            self.plan_shown = plan
            self.plan.display = bool(plan[0])
            self.plan.refresh(layout=True)
        mode = self.kind if self.waiting else 'hold' if self.holding else 'busy' if busy else 'voice' if self.agent.mic else 'idle'
        if mode != self.mode:
            self.mode = mode
            self.query_one('#box').set_class(self.waiting, 'waiting')
            self.prompt.placeholder = Content({
                'confirm': 'The agent waits for you: y / n', 'ask': 'The agent waits for your answer',
                'hold': 'Say what you want done. It starts when loading is finished', 'busy': 'Add or correct something. Esc stops',
                'voice': 'Speak or type what you want done', 'idle': 'Say what you want done'}[mode])
        if self.meter.display != bool(self.agent.mic):
            self.meter.display = bool(self.agent.mic)
        if self.agent.mic:
            self.meter.styles.width = 20 if self.size.width >= 60 else 9
            self.meter.refresh()
        self.bar.refresh()

    @property
    def holding(self):
        return any(t and not t.done() for t in (self.loading, self.job))

    @property
    def waiting(self):
        return bool(self.agent.asking and not self.agent.asking.done())

    def show(self, kind, d, t):
        text = d.get('text')
        text = '' if text is None else str(text)
        if kind not in ('think', 'thought', 'status', 'plan', 'note') and self.live:    # an error can end a thought without a word
            self.end_thought('', t)
        if kind == 'status':
            self.set_state(short(clean(text), 80)[:1].upper() + short(clean(text), 80)[1:], ACCENT)
        elif kind == 'thinking':
            self.live = self.add(Thought(t))
            self.set_state('Thinking', ACCENT)
        elif kind == 'think':
            if self.live:
                self.live.text += text
                self.live.refresh(layout=True)
        elif kind == 'thought':
            self.end_thought(text, t)
            self.set_state('Working', ACCENT)
        elif kind == 'action':
            name = d.get('name', '?')
            self.acting = self.add(Action(name, d.get('args'), classes='' if self.items and isinstance(self.items[-1], Thought) else 'gap'))
            self.set_state('Working', ACCENT)
        elif kind == 'result':
            if self.acting:
                self.acting.result, self.acting.ok = text, bool(d.get('ok', True))
                self.acting.refresh(layout=True)
                self.acting = None
            else:
                self.add(Line(text, '  └ ', DIM if d.get('ok', True) else YELLOW, 3))
        elif kind == 'plan':
            pass                                                     # refresh_frame looks at the plan itself
        elif kind == 'note':
            if not (self.acting and self.acting.name_ == 'note'):
                self.add(Line(text, '✎ ', DIM, 3, classes='gap'))
        elif kind == 'rethink':
            self.add(Line('New approach: ' + text, '↻ ', YELLOW, 4, classes='gap'))
        elif kind in ('ask', 'confirm'):
            self.kind = kind
            head = Text('The agent asks for your permission' if kind == 'confirm' else 'The agent has a question', f'bold {YELLOW}')
            foot = [Text('Type y or n', DIM)] if kind == 'confirm' else []
            self.add(Block(lambda w: [head] + lines(text, w) + foot, classes='question'))
        elif kind == 'heard':
            self.add(Line(text, '> ', FG, 12, classes='user'))
        elif kind == 'said':
            self.add(Line(text, '', FG, classes='gap'))
        elif kind == 'answer':
            self.end_action()
            self.add(answer(text))
            self.set_state('Done' if self.agent.plan else 'Ready', GREEN)
        elif kind == 'error':
            self.end_action()
            self.add(Line(text or 'Something went wrong', '✗ ', RED, 6, classes='gap'))
            self.set_state('Stopped by an error', RED)
        elif kind == 'stopped':
            self.end_action()
            self.add(Line('Stopped. Type "continue" to go on, or say what to do instead.', '■ ', DIM, classes='gap'))
            self.set_state('Stopped', YELLOW)
        elif kind == 'idle':
            self.end_action()
            if self.color == ACCENT:
                self.set_state('Ready', GREEN)
        elif text:
            self.add(Line(text, '· ', DIM, 3, classes='gap'))

    def set_state(self, text, color):
        self.state, self.color = text, color

    def end_thought(self, text, t):
        if not self.live:
            return
        w, self.live = self.live, None
        w.text, w.took = text or w.text, t - w.t0
        if w.text.strip():
            w.refresh(layout=True)
        else:
            self.items.remove(w)
            w.remove()

    def end_action(self):
        """No result will come any more, so it must not look as if it is still running."""
        if self.acting:
            self.acting.result = self.acting.result or ''
            self.acting.refresh()
            self.acting = None

    # ── the chat ──
    def add(self, widget):
        self.items.append(widget)
        self.chat.mount(widget)
        return widget

    def say_line(self, text, color=DIM, first=''):
        self.add(Line(text, first, color, classes='gap'))

    def prune(self):
        """Drops the oldest. While the user reads further up it waits, so that the text does not jump."""
        if len(self.items) > MAX_ITEMS * (1 if self.at_end else 2):
            self.chat.remove_children([self.items.popleft() for _ in range(len(self.items) - MAX_ITEMS + MAX_ITEMS // 10)])

    @property
    def at_end(self):
        return self.chat.scroll_offset.y >= self.chat.max_scroll_y - 1 or not self.chat.max_scroll_y

    # ── plan and status line ──
    def draw_plan(self, width):
        steps, busy = [(short(clean(s['text']), 300), s['done']) for s in self.agent.plan], self.agent.busy
        done = sum(d for _, d in steps)
        if not busy:
            return [Text(f'✓ All {done} steps done' if done == len(steps) else f'Plan: {done} of {len(steps)} steps done', DIM)]
        now = next((i for i, (_, d) in enumerate(steps) if not d), len(steps))
        room = 7 if self.size.height >= 30 else 4
        top = max(0, min(now - room // 2, len(steps) - room))
        out = [Text(f'Plan · {done} of {len(steps)} done', DIM)]
        for i, (text, d) in list(enumerate(steps))[top:top + room]:
            out.append(Text(f'✓ {i + 1}. {text}', FAINT) if d else Text.assemble(('▸ ', ACCENT), (f'{i + 1}. {text}', f'bold {FG}')) if i == now else Text(f'  {i + 1}. {text}', DIM))
        for l in out:
            l.truncate(width, overflow='ellipsis')
        return out

    def draw_meter(self, width):
        """The last moments of the microphone: a dot, and a bar for each 50 ms."""
        if not self.agent.mic:
            return [Text('')]
        out = Text(' ● ', RED)
        for level in list(self.agent.mic.levels)[-max(1, width - 3):]:
            out.append(WAVE[max(0, min(7, int((20 * math.log10(level + 1e-6) + 52) / 5)))], GREEN if level >= QUIET else FAINT)     # -52 to -12 dB
        return [out]

    def draw_bar(self, width):
        a, now = self.agent, time.monotonic()
        busy = a.busy or self.holding
        if now < self.quit_until:
            left = Text('Press Ctrl+C again to close', YELLOW)
        else:
            state, color = ('Waiting for you', YELLOW) if self.waiting else (self.state, self.color)
            left = Text.assemble((SPINNER[self.ticks // 2 % 10] + ' ' if busy and not self.waiting else '● ', color), (state, color))
            took = now - self.t0 if self.t0 is not None else self.took
            for part in (f'step {a.step}' if a.step else '', clock(took) if took is not None else ''):
                left.append(f' · {part}' if part else '', DIM)
        speed, used = a.engine.last.get('predicted_per_second'), a.engine.used
        surface = getattr(a.surface, 'kind', '')
        parts = ['' if self.at_end else '↓ Ctrl+End', '' if a.engine.thinking else 'no thinking', f'{speed:.0f} tokens/s' if speed else 'live' if getattr(a.engine, 'live', False) else '', f'context {used / getattr(a.engine, "context", CONTEXT):.0%}' if used else '',
                 'nothing open' if surface == 'nothing' else 'browser' if surface == 'browser' else 'desktop app' + (', your mouse' if getattr(a.surface, 'real', False) else '') if surface else '']
        parts = [p for p in parts if p]
        while parts and left.cell_len + 2 + len(' · '.join(parts)) > width:     # a narrow window: the state matters most
            parts.pop(0)
        right = Text(' · '.join(parts), DIM)
        left.truncate(max(10, width - right.cell_len - 2), overflow='ellipsis')
        left.pad_right(width - left.cell_len - right.cell_len)
        out = left + right
        out.truncate(width)
        return [out]

    # ── from the user ──
    def on_prompt_sent(self, event):
        text = clean(event.text).strip()
        self.chat.anchor()
        if text.startswith('/'):
            name, _, rest = text[1:].partition(' ')
            command = {'help': self.cmd_help, 'stop': self.cmd_stop, 'new': self.cmd_new, 'resume': self.cmd_resume, 'files': self.cmd_files,
                       'show': lambda _: self.start_job(self.show_window()), 'compact': self.cmd_compact, 'voice': self.cmd_voice, 'think': self.cmd_think, 'delay': self.cmd_delay, 'burst': self.cmd_burst, 'frames': self.cmd_frames, 'windows': self.cmd_windows, 'quit': self.cmd_quit}.get(name.lower())
            self.add(Line(text, '> ', FG, classes='user'))
            return command(rest.strip()) if command else self.say_line(f'There is no command /{name}. /help shows all commands.', YELLOW)
        if not text:
            return
        self.add(Line(text, '> ', FG, 12, classes='user'))
        if STOP.match(text):
            self.cmd_stop()
        elif self.holding:
            self.held.append(text)
        else:
            self.agent.say(text)
        self.prune()

    def cmd_help(self, _):
        self.say_line(HELP)

    def cmd_stop(self, _=''):
        if not self.halt():
            self.say_line('Nothing is running.')

    def halt(self):
        """Stops the task and forgets texts that were still waiting. Returns whether there was anything to stop."""
        held, busy = bool(self.held), self.agent.busy
        self.held.clear()
        self.agent.inbox.clear()
        self.agent.stop()
        if held and not busy:
            self.emit('stopped')
        return held or busy

    def cmd_new(self, _):
        self.halt()
        self.chat.remove_children()
        self.items.clear()
        self.live = self.acting = self.took = None
        self.muted = True                                            # nothing from the old task may turn up in the new chat
        self.events.clear()
        self.say_line('New chat.')
        self.start_job(self.forget())

    async def forget(self):
        try:
            if self.agent.task:
                await asyncio.wait({self.agent.task})
            self.agent.past, self.agent.asking = [], None
            self.agent.reset('')
            self.set_state('Ready', GREEN)
        finally:
            self.muted = False

    def start_job(self, work):
        before = self.job

        async def run():
            if before:
                await asyncio.wait({before})
            await work
        self.job = asyncio.create_task(run())

    def cmd_resume(self, which):
        if self.agent.busy or self.held:
            return self.say_line('A task is still running. Stop it first with /stop.', YELLOW)
        if not which or not self.listed:
            self.listed = [s for s in self.agent.sessions(self.agent.root) if s['status'] not in ('done', 'chat', 'idle')][:9]
        if not self.listed:
            return self.say_line('There are no unfinished tasks.')
        if not which:
            return self.say_line('Unfinished tasks, newest first:\n' + '\n'.join(f'  {i}  {short(s["goal"], 90)}  ({s["step"]} steps)' for i, s in enumerate(self.listed, 1)) + '\nType /resume and a number to go on.')
        if not which.isdecimal() or not 1 <= int(which) <= len(self.listed):
            return self.say_line(f'Give a number from 1 to {len(self.listed)}. /resume shows the list.', YELLOW)
        s, self.listed = self.listed[int(which) - 1], []
        self.held.append('continue')
        self.start_job(self.load_session(s))

    async def load_session(self, s):
        self.set_state('Opening the task', ACCENT)
        try:
            await self.agent.load(s['path'])
            self.say_line(f'Going on with: {s["goal"]}')
        except Exception as e:                                       # a damaged file must not close the chat
            self.held.clear()
            self.emit('error', text=f'This task could not be opened: {e}')

    def cmd_files(self, _):
        folder = self.agent.workspace
        files = sorted((f for f in folder.rglob('*') if f.is_file()), key=lambda f: f.stat().st_mtime, reverse=True) if folder.exists() else []
        rows = [f'  {f.relative_to(folder)}  ({size(f.stat().st_size)})' for f in files[:30]]
        self.say_line('\n'.join([str(folder), *(rows or ['  No files yet.']), *([f'  and {len(files) - 30} more'] if len(files) > 30 else [])]))

    async def show_window(self):
        try:
            await self.agent.surface.show()
            self.say_line('The window is in front now. The agent keeps working in it; put it anywhere you like.')
        except Exception as e:                                       # nothing open yet, or just closed
            self.say_line(f'There is no window to show: {e}', YELLOW)

    def cmd_delay(self, text):
        engine = self.agent.engine
        if not getattr(engine, 'live', False):
            return self.say_line('The delay is only for live mode, not for --turn.', YELLOW)
        if text:
            try:
                engine.delay = delay(text)
            except ValueError as e:
                return self.say_line(str(e), YELLOW)
        self.say_line('Delay: auto. It looks again as soon as the page reacts, after 0.2 s at the latest.' if engine.delay is None else f'Delay: {engine.delay:g} s after every action.')

    def cmd_burst(self, text):
        engine = self.agent.engine
        if not getattr(engine, 'live', False):
            return self.say_line('Bursts are only for live mode, not for --turn.', YELLOW)
        if text:
            most, _, gap = text.partition(' ')
            try:
                engine.burst, engine.burst_delay = burst(most, gap or str(engine.burst_delay))
            except ValueError as e:
                return self.say_line(str(e), YELLOW)
        self.say_line('Bursts are off: one action from each look.' if engine.burst == 1 else f'Bursts: up to {engine.burst} actions from each look, {engine.burst_delay:g} s apart.')

    def cmd_frames(self, kind):
        engine = self.agent.engine
        if not getattr(engine, 'live', False):
            return self.say_line('This is only for live mode. Turn mode always sends detailed pictures.', YELLOW)
        if kind:
            try:
                engine.frames = frames(kind)
            except ValueError as e:
                return self.say_line(str(e), YELLOW)
        self.say_line('Frames: hd. The model sees more detail, but each step takes longer.' if engine.frames == 'hd' else 'Frames: compressed. Fast, but small things in pictures are hard to see.')

    def cmd_windows(self, where):
        try:
            front = windows(where) if where else not self.agent.front
        except ValueError as e:
            return self.say_line(str(e), YELLOW)
        self.agent.place(front)
        self.say_line('Windows: foreground. It works in front, and in apps with your mouse and keyboard. It waits while you use another window. Esc stops it.' if front
                      else 'Windows: background. It works behind your windows; your mouse and keyboard stay yours.')
        if front and self.agent.busy and self.agent.surface is self.agent.browser:
            self.start_job(self.show_window())

    def cmd_voice(self, which):
        if not getattr(self.agent.engine, 'live', False):
            return self.say_line('Voice is only for live mode, not for --turn.', YELLOW)
        if which.lower() not in ('', 'on', 'off'):
            return self.say_line('Use /voice on or /voice off.', YELLOW)
        on = which.lower() == 'on' if which else not self.agent.mic
        try:
            self.agent.voice(on)
        except OSError as e:
            return self.say_line(f'Voice is not possible: {e}', YELLOW)
        self.say_line(f'Voice is on: {self.agent.mic.name}. Permission questions still need a typed y.' if on else 'Voice is off.')

    def cmd_compact(self, focus):
        if self.held or self.job and not self.job.done():
            return self.say_line('Something is still loading. Try /compact again in a moment.', YELLOW)
        told = self.agent.ask_compact(focus)
        if told:
            self.say_line(told)

    def cmd_think(self, which):
        engine, which = self.agent.engine, which.lower()
        if which not in ('', 'on', 'off'):
            return self.say_line('Use /think on or /think off.', YELLOW)
        engine.thinking = which == 'on' if which else not engine.thinking
        self.say_line('Thinking is on.' if engine.thinking else 'Thinking is off. It acts at once, which is faster, but it makes more mistakes.')

    def cmd_quit(self, _):
        self.exit()

    async def load_model(self):
        self.set_state('Loading the model', ACCENT)
        try:
            await self.agent.engine.ensure(lambda s: self.emit('status', text=s))
            self.emit('idle')
        except Exception as e:                                       # shown to the user; the next request tries again
            self.held.clear()
            self.emit('error', text=f'The model could not be loaded: {e}\nSend a request to try again.')

    async def close_agent(self):
        """Must run at the end, whatever happened: it ends the model server."""
        tasks = [t for t in (self.loading, self.job) if t and not t.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.agent.close()

    # ── keys ──
    def action_interrupt(self):
        chosen = self.prompt.selected_text or self.screen.get_selected_text()
        if chosen:
            self.copy_to_clipboard(chosen)
            self.prompt.move_cursor(self.prompt.cursor_location)
            self.screen.clear_selection()
        elif time.monotonic() < self.quit_until:
            self.exit()
        else:
            self.quit_until = time.monotonic() + 2

    async def action_quit(self):
        self.exit()

    def action_stop(self):
        self.halt()

    def action_thoughts(self):
        self.thoughts = not self.thoughts
        self.redraw()

    def action_full(self):
        self.full = not self.full
        self.redraw()

    def redraw(self):
        for w in self.items:
            if isinstance(w, Block):
                w.refresh(layout=True)

    def action_page(self, way):
        (self.chat.scroll_page_up if way < 0 else self.chat.scroll_page_down)(animate=False)

    def action_newest(self):
        self.chat.anchor()

    def on_markdown_link_clicked(self, event):
        if re.match(r'https?://', event.href, re.I):                 # never start a local file from the model's text
            self.open_url(event.href)


def answer(text):
    """HTML is shown as typed, and each line break is kept (plain Markdown would join the lines)."""
    text = re.sub(r'(?<=\S)[ ]*\n(?=[ ]*\S)', '  \n', clean(text).strip())
    return Markdown(text, classes='answer', open_links=False, parser_factory=lambda: MarkdownIt('gfm-like', {'html': False}))


def clock(s):
    s = int(s)
    return f'{s}s' if s < 60 else f'{s // 60}m {s % 60:02}s' if s < 3600 else f'{s // 3600}h {s // 60 % 60:02}m'


def size(n):
    return f'{n} bytes' if n < 1024 else f'{n / 1024:.0f} KB' if n < 1024 ** 2 else f'{n / 1024 ** 2:.1f} MB'


def set_title(text=TITLE):
    ctypes.windll.kernel32.SetConsoleTitleW(text)
