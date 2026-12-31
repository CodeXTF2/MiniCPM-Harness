"""A Chrome window of the agent's own, driven through the DevTools protocol. The user's mouse, keyboard and own browser are not used.
Its window opens behind all others and never takes the focus. It also works while it is covered or minimized."""
import asyncio, base64, contextlib, ctypes, io, json, os, re, subprocess, threading, time
from ctypes import wintypes
from pathlib import Path
from urllib.parse import quote_plus, urlparse
import websockets
from PIL import Image, ImageChops
from .rules import NEVER
from .server import DATA, spawn

JS = (Path(__file__).parent / 'page.js').read_text(encoding='utf-8')
CHROME = [r'C:\Program Files\Google\Chrome\Application\chrome.exe', r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
          r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe']
KEYS = {'enter': ('Enter', 13, '\r'), 'return': ('Enter', 13, '\r'), 'tab': ('Tab', 9, ''), 'esc': ('Escape', 27, ''), 'escape': ('Escape', 27, ''), 'space': (' ', 32, ' '), 'spacebar': (' ', 32, ' '),
        'backspace': ('Backspace', 8, ''), 'delete': ('Delete', 46, ''), 'del': ('Delete', 46, ''), 'left': ('ArrowLeft', 37, ''), 'up': ('ArrowUp', 38, ''), 'right': ('ArrowRight', 39, ''), 'down': ('ArrowDown', 40, ''),
        'home': ('Home', 36, ''), 'end': ('End', 35, ''), 'pageup': ('PageUp', 33, ''), 'pagedown': ('PageDown', 34, ''), 'insert': ('Insert', 45, ''), 'plus': ('+', 187, '+'), 'minus': ('-', 189, '-')}
MODS = {'alt': (1, 'Alt', 18), 'ctrl': (2, 'Control', 17), 'control': (2, 'Control', 17), 'cmd': (2, 'Control', 17), 'shift': (8, 'Shift', 16)}
PLAIN, SHIFTED = "1234567890-=[]\\;',./`", '!@#$%^&*()_+{}|:"<>?~'          # US layout
PUNCT = {'-': (189, 'Minus'), '=': (187, 'Equal'), '[': (219, 'BracketLeft'), ']': (221, 'BracketRight'), '\\': (220, 'Backslash'), ';': (186, 'Semicolon'), "'": (222, 'Quote'),
         ',': (188, 'Comma'), '.': (190, 'Period'), '/': (191, 'Slash'), '`': (192, 'Backquote')}


SWAPPED = 'context|navigated|active page'                              # errors while another page comes in
CLOSED = 'the browser window was closed; use open_url to open it again'


class ToolError(Exception):
    """A problem the model should read and work around."""


class DialogOpen(ToolError):
    """The page waits for an answer to its alert, confirm or prompt box."""


class TabGone(ToolError):
    pass


def parse_key(spec):
    """'ctrl+a' -> (modifiers, (key, key code, text))"""
    spec = spec if spec == ' ' else spec.strip()
    *mods, last = [p.strip() or p for p in re.split(r'\+(?=.)', spec)]
    unknown = ToolError(f'unknown key "{spec}". Use names like enter, tab, esc, up, down, left, right, space, ctrl+a, or a single character. For words use type_text')
    if any(m.lower() not in MODS for m in mods):
        raise unknown
    mods = [MODS[m.lower()] for m in mods]
    k = re.sub(r'[\s_-]+', '', last.lower()).removeprefix('arrow') if len(last) > 1 else last
    if last == ' ' or k in KEYS:
        return mods, KEYS.get(k) or KEYS['space']
    if re.fullmatch(r'f([1-9]|1[0-2])', k):
        return mods, (k.upper(), 111 + int(k[1:]), '')
    if len(last) != 1:
        raise unknown
    if any(m[0] == 8 for m in mods):
        last = SHIFTED[PLAIN.index(last)] if last in PLAIN else last.upper()
    base = PLAIN[SHIFTED.index(last)] if last in SHIFTED else last
    vk = ord(base.upper()) if base.isascii() and base.isalnum() else PUNCT.get(base, (0,))[0]
    return mods, (last, vk, '' if any(m[0] != 8 for m in mods) else last)


def picture(png_or_jpeg):
    return Image.open(io.BytesIO(png_or_jpeg)).convert('L').resize((64, 40))


def smaller(b64, part_x, part_y, width, quality):
    """The given part of a picture, from its top left corner (the rest are scroll bars), at most this wide."""
    img, out = Image.open(io.BytesIO(base64.b64decode(b64))), io.BytesIO()
    w, h = img.width * min(1, part_x or 1), img.height * min(1, part_y or 1)
    k = min(1, width / w)
    img.resize((max(1, round(w * k)), max(1, round(h * k))), Image.BILINEAR, (0, 0, w, h), reducing_gap=2).save(out, 'JPEG', quality=quality)
    return base64.b64encode(out.getvalue()).decode()


def picture_change(a, b):
    """Share of the picture that differs, 0..1."""
    if a is None or b is None:
        return 1.0
    return sum(ImageChops.difference(a, b).histogram()[14:]) / (64 * 40)


def changed_cells(a, b):
    """The cells of a coarse grid (8 x 8 picture points each) that differ between two grey pictures."""
    if a.size != b.size:
        return {(-1, -1)}
    d = ImageChops.difference(a, b).point(lambda v: 255 if v > 24 else 0).reduce(8)
    return {(i % d.width, i // d.width) for i, v in enumerate(d.tobytes()) if v >= 12}


def grow(cells):
    """Joins neighbouring cells into full rectangles with a margin: something that moves there will also touch the cells in between."""
    left, out = set(cells), set()
    while left:
        todo, group = [left.pop()], []
        while todo:
            x, y = todo.pop()
            group.append((x, y))
            near = {(x + i, y + j) for i in range(-2, 3) for j in range(-2, 3)} & left
            left -= near
            todo += near
        xs, ys = [c[0] for c in group], [c[1] for c in group]
        out |= {(x, y) for x in range(min(xs) - 1, max(xs) + 2) for y in range(min(ys) - 1, max(ys) + 2)}
    return out


user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
for f in ('SetForegroundWindow', 'IsIconic', 'IsZoomed'):
    getattr(user32, f).argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, wintypes.LPRECT]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MonitorFromPoint.argtypes, user32.MonitorFromPoint.restype = [wintypes.POINT, wintypes.DWORD], wintypes.HMONITOR
user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
user32.GetAncestor.argtypes, user32.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
user32.GetAsyncKeyState.restype = ctypes.c_short
ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [ENUM, wintypes.LPARAM]
MINIMIZED, RESTORED, MINIMIZE = 7, 4, 6                              # the first two leave the focus alone, the last gives it back to the user's window
NOSIZE, NOMOVE, NOACTIVATE, BOTTOM = 1, 2, 16, 1


def hand_over(h):
    """Gives the focus back to the window the user was in."""
    now = user32.GetForegroundWindow()
    if not h or now == h or not user32.IsWindowVisible(h) or user32.IsIconic(h):
        return
    mine, other = ctypes.windll.kernel32.GetCurrentThreadId(), user32.GetWindowThreadProcessId(now, None) if now else 0
    joined = other and user32.AttachThreadInput(mine, other, True)   # Windows lets only the program in front do this
    user32.SetForegroundWindow(h)
    if joined:
        user32.AttachThreadInput(mine, other, False)


def chrome_windows(pid):
    """The visible top-level browser windows of a process, front to back."""
    out = []

    def each(h, _):
        owner, name = wintypes.DWORD(), ctypes.create_unicode_buffer(64)
        user32.GetWindowThreadProcessId(wintypes.HWND(h), ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(wintypes.HWND(h)):
            user32.GetClassNameW(wintypes.HWND(h), name, 64)
            if name.value == 'Chrome_WidgetWin_1' and user32.GetWindowLongW(wintypes.HWND(h), -16) & 0x40000:    # can be resized, so no tooltip or bubble
                out.append(h)
        return True
    user32.EnumWindows(ENUM(each), 0)
    return out


@contextlib.contextmanager
def real_pixels():
    """Screen positions in real pixels, whatever the scaling of the screens."""
    old = user32.SetThreadDpiAwarenessContext(-4)
    try:
        yield
    finally:
        user32.SetThreadDpiAwarenessContext(old)


class Browser:
    ENGINES = {'Google': 'https://www.google.com/search?q=', 'DuckDuckGo': 'https://duckduckgo.com/?q=', 'Bing': 'https://www.bing.com/search?q='}
    kind = 'browser'
    NAV_LIMIT = 20                                                   # seconds a site has to answer

    asked = 0                                                        # when the user last asked for a window from the taskbar
    never = frozenset(NEVER)                                         # what stays blocked here, from prompt.md
    quick = False                                                    # live mode: hardly any wait after an action. The model sees when the page is not ready, and waits by itself
    hurry = None                                                     # seconds until the next action of a burst, which follows without a look
    delay = staticmethod(lambda: None)                               # live mode: a fixed wait after an action instead, in seconds
    GLANCE, PARSE, BETWEEN = 0.2, 0.8, 0.15                          # seconds, live mode: the longest wait after an action, for a new page to be read in, and between two keys

    def __init__(self, profile=None, downloads=None):
        self.profile = Path(profile or DATA / 'chrome-profile')
        self.downloads = Path(downloads or DATA / 'workspace' / 'downloads')
        self.ws = self.reader = self.proc = None
        self.n, self.pid, self.known = 0, None, set()
        self.events, self.captcha_at = [], []                       # search engines that asked for a CAPTCHA
        self.place_file, self.place, self.place_time = self.profile.with_name(self.profile.name + '-window.json'), None, 0
        self._reset()

    def _reset(self):
        self.sessions, self.order, self.tabs, self.current, self.waiting = {}, [], [], None, {}
        self.dialog, self.opened, self.awake = None, asyncio.Event(), None
        self.private = set()                                         # incognito profiles: their data is gone when their last tab is closed
        self.nav, self.net, self.files, self.crashed = {}, {}, {}, set()  # sessions waiting for a new page, running requests, downloads, crashed tabs

    # ── connection ──
    @property
    def is_open(self): return bool(self.ws and self.reader and not self.reader.done())

    async def start(self):
        if self.is_open:
            return
        self._reset()                                                # sessions: target id -> session id
        port_file = self.profile / 'DevToolsActivePort'
        if self.proc:                                                # an old Chrome that is still closing would swallow the new one
            try:
                await asyncio.to_thread(self.proc.wait, 5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                await asyncio.to_thread(self.proc.wait, 5)
            self.proc = None
        if not await self._connect(port_file):                       # a window left over from an earlier run is reused
            exe = next((p for p in CHROME if os.path.exists(p)), None)
            if not exe:
                raise ToolError('Google Chrome is not installed')
            self.profile.mkdir(parents=True, exist_ok=True)
            port_file.unlink(missing_ok=True)
            low = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=MINIMIZED)
            self.proc = spawn([exe, f'--user-data-dir={self.profile}', '--remote-debugging-port=0', '--no-first-run', '--no-default-browser-check',
                               '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
                               '--disable-features=CalculateNativeWinOcclusion,Translate,Prerender2', '--deny-permission-prompts', '--window-size=1280,900', '--hide-crash-restore-bubble',
                               '--no-startup-window'],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=low)
            self.pid, self.known = self.proc.pid, set()
            for _ in range(80):
                await asyncio.sleep(0.25)
                if await self._connect(port_file):
                    break
            else:
                raise ToolError('Chrome did not start')
        self.downloads.mkdir(parents=True, exist_ok=True)
        await self.send('Browser.setDownloadBehavior', behavior='allow', downloadPath=str(self.downloads), eventsEnabled=True)
        await self.send('Target.setDiscoverTargets', discover=True)
        self.private = set((await self.send('Target.getBrowserContexts'))['browserContextIds'])
        pid = next(p['id'] for p in (await self.send('SystemInfo.getProcessInfo'))['processInfo'] if p['type'] == 'browser')
        if pid != self.pid:                                          # a window from an earlier run stays where the user has it
            self.pid, self.known = pid, set(chrome_windows(pid))
        await self._sync()

    def _put_back(self, wait, rect=None):
        """Puts a new window behind all others. Windows that are already known are never moved: they belong to the user."""
        end = time.time() + wait
        while not (new := [h for h in chrome_windows(self.pid) if h not in self.known]):
            if time.time() > end:
                return
            time.sleep(0.005)
        user = user32.GetForegroundWindow()
        with real_pixels():
            for h in new:
                self.known.add(h)
                if user32.GetForegroundWindow() == h:
                    user32.ShowWindow(h, MINIMIZE)
                user32.SetWindowPos(h, BOTTOM, 0, 0, 0, 0, NOSIZE | NOMOVE | NOACTIVATE)
                if user32.IsIconic(h):
                    user32.ShowWindow(h, RESTORED)
                for _ in range(2 if rect else 1):                    # twice: a screen with another scaling changes the size once
                    user32.SetWindowPos(h, BOTTOM, *(rect or (0, 0, 0, 0)), NOACTIVATE | (0 if rect else NOSIZE | NOMOVE))
                if user not in new and user32.GetForegroundWindow() == h:    # Windows sometimes gives it the focus all the same
                    hand_over(user)

    def _saved_place(self):
        """Where the user left the window, if its title bar would still be on a connected screen."""
        try:
            x, y, w, h = (int(v) for v in json.loads(self.place_file.read_text()))
        except (OSError, ValueError, TypeError):
            return None
        with real_pixels():
            return (x, y, w, h) if w >= 300 and h >= 300 and user32.MonitorFromPoint(wintypes.POINT(x + w // 2, y + 20), 0) else None

    def _remember_place(self, every=0):
        if time.time() - self.place_time < every:
            return
        self.place_time = time.time()
        with real_pixels():
            for h in [h for h in chrome_windows(self.pid) if not user32.IsIconic(h) and not user32.IsZoomed(h)][-1:]:
                r = wintypes.RECT()
                user32.GetWindowRect(h, ctypes.byref(r))
                place = [r.left, r.top, r.right - r.left, r.bottom - r.top]
                if place != self.place:
                    with contextlib.suppress(OSError):
                        self.place_file.write_text(json.dumps(place))
                        self.place = place

    async def show(self):
        """Brings the browser window with the current tab in front, for example when the user has to sign in."""
        await self.start()
        await self._sync()
        await self.send('Target.activateTarget', targetId=self.current)
        for h in chrome_windows(self.pid)[:1]:
            if user32.IsIconic(h):
                user32.ShowWindow(h, RESTORED)
            for level in (-1, -2):                                   # to the top and no longer always on top: Windows may refuse the focus to a background program, but not this
                user32.SetWindowPos(h, level, 0, 0, 0, 0, 3)
            user32.SetForegroundWindow(h)

    async def _connect(self, port_file):
        try:
            port, path = port_file.read_text().split('\n')[:2]
            self.ws = await websockets.connect(f'ws://127.0.0.1:{int(port)}{path}', max_size=None, open_timeout=3, proxy=None)
        except (OSError, ValueError, asyncio.TimeoutError, websockets.WebSocketException):
            return False
        self.reader = asyncio.create_task(self._read())
        return True

    async def _read(self):
        try:
            async for raw in self.ws:
                m = json.loads(raw)
                if 'id' in m:
                    f = self.waiting.pop(m['id'], None)
                    if f and not f[0].done():
                        f[0].set_exception(ToolError(m['error'].get('message', 'browser error'))) if 'error' in m else f[0].set_result(m.get('result', {}))
                    continue
                self._event(m.get('method'), m.get('params', {}), m.get('sessionId'))
        except websockets.WebSocketException:
            pass
        finally:
            self._fail(None, ToolError(CLOSED))

    def _event(self, name, p, session):
        if name == 'Page.javascriptDialogOpening':
            self.dialog = {'type': p['type'], 'message': p['message'], 'default': p.get('defaultPrompt', ''), 'session': session}
            self.opened.set()
        elif name == 'Page.javascriptDialogClosed':
            self._no_dialog()
        elif name == 'Network.requestWillBeSent' and p.get('type') in ('Document', 'XHR', 'Fetch'):
            main = p['type'] == 'Document' and self.sessions.get(p.get('frameId')) == session   # the main frame has the id of its tab
            if main:
                self.nav[session] = p['requestId'], time.time()
            elif p['type'] != 'Document':
                self.net[p['requestId']] = (session, time.time())
        elif name in ('Network.loadingFinished', 'Network.loadingFailed'):
            self.net.pop(p['requestId'], None)
            if self.nav.get(session, ('',))[0] == p['requestId']:
                del self.nav[session]
        elif name == 'Page.frameNavigated' and 'parentId' not in p['frame']:
            self.nav.pop(session, None)
            self.net = {k: v for k, v in self.net.items() if v[0] != session}
        elif name == 'Browser.downloadWillBegin':
            self.files[p['guid']] = p.get('suggestedFilename')
            self.events.append(f'download started: {p.get("suggestedFilename")}')
        elif name == 'Browser.downloadProgress' and p.get('state') in ('completed', 'canceled'):
            file = self.files.pop(p['guid'], None)
            self.events.append(f'download {"finished" if p["state"] == "completed" else "failed"}: {Path(p["filePath"]).name if p.get("filePath") else file}')
        elif name == 'Target.targetCreated' and p['targetInfo'].get('openerId'):
            asyncio.get_running_loop().run_in_executor(None, self._put_back, 1)      # if it is a window of its own
        elif name == 'Target.targetCrashed':
            self.crashed.add(p['targetId'])
            self._fail(self.sessions.get(p['targetId']), ToolError('the page crashed; open it again with open_url'))
        elif name == 'Target.detachedFromTarget':
            self._fail(p['sessionId'], TabGone('the tab was closed'))
            if self.dialog and self.dialog['session'] == p['sessionId']:
                self._no_dialog()

    def _fail(self, session, error):
        """Ends all commands of a session, or of all sessions: no answer will come any more."""
        for f, s in list(self.waiting.values()):
            if not f.done() and (session is None or s == session):
                f.set_exception(error)
                f.exception()                                        # not "never retrieved" if nobody waits any longer

    def _no_dialog(self):
        self.dialog = None
        self.opened.clear()

    async def send(self, method, session=None, timeout=20, **params):
        if not self.ws or self.reader.done():
            raise ToolError(CLOSED)
        self.n += 1
        n, f = self.n, asyncio.get_running_loop().create_future()
        self.waiting[n] = f, session
        try:
            await self.ws.send(json.dumps({'id': n, 'method': method, 'params': params, **({'sessionId': session} if session else {})}))
            return await asyncio.wait_for(f, timeout)
        except websockets.WebSocketException:
            raise ToolError(CLOSED) from None
        except asyncio.TimeoutError:
            raise ToolError(f'the page did not respond ({method})') from None
        finally:
            self.waiting.pop(n, None)

    async def page(self, method, **params):
        """A command to the current tab. While a dialog is open the page answers nothing, so that ends the wait."""
        if self.current not in self.sessions:
            raise ToolError('no page is open; use open_url')
        if self.current in self.crashed:
            raise ToolError('the page crashed; open it again with open_url')
        if not self.dialog:
            task, box = asyncio.ensure_future(self.send(method, self.sessions[self.current], **params)), asyncio.ensure_future(self.opened.wait())
            try:
                await asyncio.wait({task, box}, return_when=asyncio.FIRST_COMPLETED)
                if task.done():
                    return task.result()
            finally:
                box.cancel()
                task.cancel()
        raise DialogOpen(f'a {(self.dialog or {}).get("type", "dialog")} box is open; answer it with answer_dialog first')

    @contextlib.contextmanager
    def reacting(self):
        """For input: that the page opens a dialog or closes its tab is an effect, not an error."""
        away, stop = [h for h in chrome_windows(self.pid) if user32.IsIconic(h)], threading.Event()
        guard = threading.Thread(target=self._stay_away, args=(away, user32.GetForegroundWindow(), stop), daemon=True) if away else None
        if guard:
            guard.start()
        try:
            yield
        except (DialogOpen, TabGone):
            pass
        finally:
            stop.set()

    def _stay_away(self, away, user, stop):
        """Chrome takes a minimized window out of the taskbar when a script opens a tab. It goes straight back, unless the user asked for it."""
        while not stop.wait(0.003):
            if any(user32.GetAsyncKeyState(k) & 0x8000 for k in (0x5B, 0x5C, 0x12)):    # Windows key, Alt+Tab
                self.asked = time.time()
            if user32.GetAsyncKeyState(1) & 0x8000:                  # a click on the taskbar
                at, name = wintypes.POINT(), ctypes.create_unicode_buffer(64)
                user32.GetCursorPos(ctypes.byref(at))
                user32.GetClassNameW(user32.GetAncestor(user32.WindowFromPoint(at), 2), name, 64)
                if re.search('Tray|TaskList|Xaml|Multitasking', name.value):
                    self.asked = time.time()
            for h in [h for h in away if not user32.IsIconic(h)]:
                if time.time() - self.asked < 1:
                    away.remove(h)
                    continue
                user32.ShowWindow(h, MINIMIZE)
                hand_over(user)

    async def _sync(self):
        """Follows tabs that were opened or closed. A new tab becomes the current one."""
        def pages(r):
            return [t for t in r['targetInfos'] if t['type'] == 'page' and not t.get('subtype') and not t['url'].startswith('devtools:')]
        private = set(self.private)
        found, note = pages(await self.send('Target.getTargets')), None
        if not found:                                                # Chrome was just started, or the last tab was closed
            try:
                await self._window()
            except ToolError:                                        # Chrome is just closing
                await asyncio.wait({self.reader}, timeout=5)
                raise ToolError(CLOSED) from None
            found = pages(await self.send('Target.getTargets'))
        for t in found:
            i = t['targetId']
            if i not in self.sessions:
                try:
                    s = self.sessions[i] = (await self.send('Target.attachToTarget', targetId=i, flatten=True))['sessionId']
                    await self.send('Page.enable', s)
                    await self.send('Page.addScriptToEvaluateOnNewDocument', s, source=JS)
                    await self.send('Network.enable', s)
                    await self.send('Emulation.setFocusEmulationEnabled', s, enabled=True)   # the page works as if its window and tab were in front
                except ToolError:                                    # closed again already
                    if self.reader.done():
                        raise
                    self.sessions.pop(i, None)
                    continue
                if self.current:
                    note = 'a new tab opened and is now shown'
                self.current = i
        self.sessions = {t['targetId']: self.sessions[t['targetId']] for t in found if t['targetId'] in self.sessions}
        self.order = [t for t in self.order if t in self.sessions] + [t for t in self.sessions if t not in self.order]
        if self.current not in self.sessions:
            self.current, note = (self.order[-1] if self.order else None), 'the tab was closed'
        self.tabs = [next(t for t in found if t['targetId'] == i) for i in self.order]
        for c in private - {t.get('browserContextId') for t in found}:
            self.private.discard(c)
            with contextlib.suppress(ToolError):
                await self.send('Target.disposeBrowserContext', browserContextId=c)
        await self._wake()
        self._remember_place(10)
        return note

    async def _window(self, **context):
        """A new window behind all others."""
        t = await self.send('Target.createTarget', url='about:blank', newWindow=True, background=True, windowState='minimized', left=60, top=40, width=1280, height=900, **context)
        await asyncio.to_thread(self._put_back, 5, self._saved_place())
        return t['targetId']

    def _context(self):
        """For new tabs: the incognito profile of the current tab, if it has one."""
        c = next((t.get('browserContextId') for t in self.tabs if t['targetId'] == self.current), None)
        return {'browserContextId': c} if c in self.private else {}

    async def _incognito(self):
        """Shows the incognito tab that is open, or opens a window for one."""
        if self._context():
            return
        t = next((t['targetId'] for t in self.tabs if t.get('browserContextId') in self.private), None)
        if not t:
            c = (await self.send('Target.createBrowserContext'))['browserContextId']
            await self.send('Browser.setDownloadBehavior', behavior='allow', downloadPath=str(self.downloads), eventsEnabled=True, browserContextId=c)
            t = await self._window(browserContextId=c)
            self.private.add(c)
            await self._sync()
        self.current = t
        await self._wake()

    async def _wake(self):
        """Chrome draws a minimized window only once a second. A running screencast, of which no frame is ever sent, keeps the current tab at full speed."""
        s = self.sessions.get(self.current)
        if s == self.awake:
            return
        with contextlib.suppress(ToolError):
            if self.awake in self.sessions.values():
                await self.send('Page.stopScreencast', self.awake, timeout=3)
            if s:
                await self.send('Page.startScreencast', s, timeout=3, format='jpeg', quality=1, maxWidth=16, maxHeight=16, everyNthFrame=1_000_000)
        self.awake = s

    async def js(self, expr, timeout=10, tries=3, later=False):
        """later: the page answers when it is ready to, with a promise."""
        code = f'(()=>{{if(!window.__agent){{{JS}}}return ({expr})}})()'
        while True:
            tries -= 1
            try:
                r = await self.page('Runtime.evaluate', expression=code, returnByValue=True, awaitPromise=later, timeout=timeout)
                break
            except ToolError as e:
                if tries < 1 or not re.search(SWAPPED, str(e)):    # another page came in at this moment
                    raise
                await asyncio.sleep(0.2)
        if 'exceptionDetails' in r:
            raise ToolError('page script: ' + (r['exceptionDetails'].get('exception', {}).get('description') or 'error')[:200])
        return r['result'].get('value')

    def loading(self):
        """Is the current tab on its way to another page?"""
        return self.sessions.get(self.current) in self.nav

    async def _arrive(self):
        """Waits for a site that was slow to answer. Chrome lets nobody look at the old page meanwhile, so this must end."""
        while (n := self.nav.get(self.sessions.get(self.current))) and not self.dialog and not self.reader.done():
            if time.time() - n[1] > self.NAV_LIMIT:
                with contextlib.suppress(ToolError):
                    await self.page('Page.stopLoading', timeout=3)
                self.nav.pop(self.sessions.get(self.current), None)
                self.events.append(f'the next page did not answer within {self.NAV_LIMIT} seconds and was cancelled')
                return
            await asyncio.sleep(0.1)
            if not self.loading():
                await self.settle()

    async def settle(self, limit=5.0):
        """Waits until the page stops changing, or the limit. In live mode only until it has reacted."""
        if self.hurry is not None:
            return await asyncio.sleep(self.hurry)
        if self.quick:
            fixed, parse = self.delay(), self.PARSE if limit > 5 else 0
            if fixed is None or parse:
                await self.glance(self.GLANCE if fixed is None else 0, parse)
            return await asyncio.sleep(fixed or 0)
        last, still, t0 = None, 0, time.time()
        while (left := limit - (time.time() - t0)) > 0.02 and not self.dialog:
            await asyncio.sleep(min(0.12, left))
            session, now = self.sessions.get(self.current), time.time()
            if not session or self.current in self.crashed or self.reader.done():
                return
            try:
                p = await self.js('__agent.pulse()', timeout=max(0.1, min(3, limit - (now - t0))), tries=1)
            except TabGone:
                return
            except ToolError:                                        # navigating
                last, still = None, 0
                continue
            fetching = any(s == session and now - t < 2.5 for s, t in self.net.values())     # older ones are long polls
            still = still + 1 if p == last and ' loading ' not in p and not self.loading() and not fetching else 0
            last = p
            if still >= 3 and (' complete ' in p or now - t0 > 2.5):
                return
            if now - t0 > max(3, limit * 0.6) and ' complete ' in p and not self.loading() and not fetching:     # a page that never stands still
                return

    async def glance(self, limit, parse=0):
        """Until the page has changed because of the last input and has drawn that. What moves on its own does not count.
        parse: how long a new page may take to be read in."""
        t0 = time.time()
        with contextlib.suppress(DialogOpen, TabGone):
            try:
                await self.js(f'__agent.reacted({int(limit * 1000)},{int(parse * 1000)})', timeout=limit + parse + 1, tries=1, later=True)
            except ToolError:                                        # another page is coming in
                await asyncio.sleep(max(0, limit - (time.time() - t0)))

    def busy(self):
        """Is data on its way that the page has just asked for? Older requests are long polls."""
        s = self.sessions.get(self.current)
        return any(x == s and time.time() - t < 2.5 for x, t in self.net.values())

    async def same_page(self):
        """Is this still the page of the last look? If not, or if a message box is open, nothing decided on that look may be done."""
        return not self.dialog and not self.loading() and await self.js('__agent.looked()')

    async def pause(self, n):
        """A turn without an action, the nth in a row. Ends as soon as something is different from the last look."""
        await self._arrive()
        await self.js('__agent.sinceLook()', tries=2)
        await self.glance(min(8, 2 ** (n - 1)))

    # ── looking ──
    async def shot(self, width=1120, quality=70, cursor=False):
        """Always taken at the size on the screen and made smaller here: Chrome would shrink the page in the visible window for a moment, a flicker."""
        v = (await self.page('Page.getLayoutMetrics'))['cssVisualViewport']
        if not v['clientWidth'] or not v['clientHeight']:
            raise ToolError('nothing of the page is drawn yet')
        full = await self.js(f'({"" if cursor else "__agent.hideCursor(true), "}[innerWidth, innerHeight])')
        try:
            r = await self.page('Page.captureScreenshot', format='jpeg', quality=max(quality, 85), captureBeyondViewport=False, optimizeForSpeed=True, timeout=10)
        finally:
            if not cursor:
                with contextlib.suppress(ToolError):
                    await self.js('__agent.hideCursor(false)', timeout=2)
        return await asyncio.to_thread(smaller, r['data'], v['clientWidth'] / max(1, full[0]), v['clientHeight'] / max(1, full[1]), width, quality)

    async def look(self):
        """The current state: {'head','text','url','visual','b64','thumb'}."""
        note = None if self.dialog else await self._sync()
        if note:
            self.events.append(note)
            await self.settle()
        await self._arrive()
        try:
            p = await self.js('__agent.look()')
            loading = self.quick and (p['loading'] or self.busy())
        except DialogOpen:
            d = self.dialog or {'type': 'dialog', 'message': '', 'default': ''}
            text = 'The page asks whether you really want to leave it; changes may be lost. accept = leave.' if d['type'] == 'beforeunload' else f'Message: "{d["message"][:1500]}"' + (f'\nSuggested answer: "{d["default"]}"' if d['default'] else '')
            return {'head': f'BROWSER: a {d["type"]} box is open', 'text': text + '\nAnswer it with answer_dialog.', 'url': 'dialog', 'captcha': False, 'visual': False, 'b64': None, 'thumb': None}
        try:
            b64 = await self.shot()
        except DialogOpen:
            return await self.look()
        except ToolError:                                            # the text alone is still useful
            if self.reader.done() or self.current in self.crashed:
                raise
            b64 = None
        tabs = ''
        if len(self.tabs) > 1:
            tabs = '\nTabs: ' + ' · '.join(f'{i}{"*" if t["targetId"] == self.current else ""} "{t["title"][:40]}"{" incognito" if t.get("browserContextId") in self.private else ""}' for i, t in enumerate(self.tabs, 1)) + ' (* = shown)'
        pos = ' · '.join(x for x in (f'{p["above"]} screens above' if p['above'] else '', f'{p["below"]} screens below, scroll to see them' if p['below'] else 'end of page') if x)
        blank = p['url'] == 'about:blank'
        if loading and not blank:
            tabs += '\nStill loading. If what you need is not there yet, call wait.'
        private = bool(self._context())
        return {'private': private, 'head': (f'BROWSER{" (incognito)" if private else ""}: "{p["title"][:150]}" {p["url"][:200]}\n({pos}){tabs}' if not blank else f'BROWSER{" (incognito)" if private else ""}: empty tab. Use search_web or open_url.{tabs}'), 'text': p['text'], 'url': p['url'], 'captcha': p['captcha'],
                'visual': p['pictures'] >= 2 or p['controls'] < 4, 'b64': None if blank else b64, 'thumb': picture(base64.b64decode(b64)) if b64 else None}

    def take_events(self):
        e, self.events = self.events, []
        return e

    # ── acting ──
    async def open_url(self, url, incognito=False):
        url = url.strip()
        if '://' not in url:
            url = 'https://' + url
        if urlparse(url).scheme not in ('http', 'https'):
            raise ToolError('only http and https addresses can be opened')
        await self.start()
        await self._sync()
        if incognito:
            await self._incognito()
        if self.current in self.crashed:                             # a crashed tab is replaced
            old = self.current
            await self.send('Target.createTarget', url='about:blank', background=True, **self._context())
            await self._sync()
            await self.send('Target.closeTarget', targetId=old)
        limit = self.NAV_LIMIT
        try:
            r = await self.page('Page.navigate', url=url, timeout=limit)
        except (DialogOpen, TabGone):
            raise
        except ToolError as e:
            if 'did not respond' not in str(e):
                raise
            with contextlib.suppress(ToolError):
                await self.page('Page.stopLoading', timeout=2)
            self.nav.pop(self.sessions.get(self.current), None)
            raise ToolError(f'could not open {url}: the site did not answer within {limit} seconds') from None
        if r.get('errorText') and 'ERR_ABORTED' not in r['errorText']:
            raise ToolError(f'could not open {url}: {r["errorText"]}')
        await self.settle(10)
        return f'opened {url}' + (' in incognito' if self._context() else '')

    async def search(self, query, incognito=False):
        for name, address in self.ENGINES.items():
            if name not in self.captcha_at:
                await self.open_url(address + quote_plus(query), incognito)
                if 'captchas' not in self.never or not await self.js('__agent.look().captcha'):
                    return f'searched {name} for "{query}"' + (f' ({" and ".join(self.captcha_at)} asked for a CAPTCHA)' if self.captcha_at else '')
                self.captcha_at.append(name)
        raise ToolError(f'{", ".join(self.captcha_at)} all ask for a CAPTCHA, which you must not solve. Open a site you know with open_url, or ask_user to solve it in the browser window')

    async def find(self, id):
        p = await self.js(f'__agent.locate({int(id)})')              # {'x','y','label','kind','type','editable'}
        if p.get('error'):
            raise ToolError({'new page': 'another page has come in. Look at the current screen', 'gone': f'[{id}] is no longer on the page. Use a number from the current screen', 'changed': f'[{id}] has just become {p.get("label", "")}. Look at the current screen', 'disabled': f'[{id}] is disabled right now',
                             'hidden': f'[{id}] is not visible'}.get(p['error'], f'[{id}] {p.get("label", "")} is covered by "{p.get("by")}". Close or accept that first'))
        return p

    async def mouse(self, x, y, count=1, button='left'):
        if 'captchas' in self.never and await self.js(f'__agent.captchaAt({x},{y})'):
            raise ToolError('this is a CAPTCHA and you must not solve it. Use another site, or ask_user to solve it in the browser window')
        await self.js(f'__agent.cursor({x},{y})')
        await self.page('Input.dispatchMouseEvent', type='mouseMoved', x=x, y=y)
        away = [h for h in chrome_windows(self.pid) if user32.IsIconic(h)]
        if away:
            await self.js('__agent.quiet()')
        for n in range(1, count + 1):
            for t in ('mousePressed', 'mouseReleased'):
                await self.page('Input.dispatchMouseEvent', type=t, x=x, y=y, button=button, clickCount=n)
        if away and not self.loading():
            with contextlib.suppress(ToolError):
                for address in dict.fromkeys(await self.js('__agent.wanted()', timeout=2, tries=1) or []):
                    await self.send('Target.createTarget', url=address, background=True, **self._context())

    async def _invalid(self):
        """Reports why the browser itself refused to send a form; its small bubble is not part of the page."""
        with contextlib.suppress(ToolError):
            if not self.dialog and not self.loading() and (bad := await self.js('__agent.takeInvalid()', tries=1)):
                self.events.append('the form was not sent. ' + '; '.join(bad))

    async def _require_page(self):
        if not self.dialog and not await self.js('__agent.looked()'):
            raise ToolError('another page has come in. Look at the current screen')

    async def click(self, id, double=False, right=False):
        p = await self.find(id)
        if p['type'] == 'file':
            raise ToolError('file pickers are not supported; ask the user to choose the file in the browser window')
        if p['type'].startswith('select-') and not right:
            raise ToolError('this is a list; use choose_option with one of its options')
        if p['type'] == 'color':
            raise ToolError('use type_text with a color such as #ff0000')
        now = ''
        with self.reacting():
            await self.mouse(p['x'], p['y'], 2 if double else 1, 'right' if right else 'left')
            await self.settle()
            await self._invalid()
            if p['kind'] in ('checkbox', 'radio', 'switch') and not self.dialog:
                now = await self.js(f'__agent.state({int(id)})')
        return f'clicked {re.sub(r" [(](not )?checked[)]", "", p["label"])}' + (f', now{now}' if now else '')

    async def click_at(self, x, y, double=False):
        await self._require_page()
        v = (await self.page('Page.getLayoutMetrics'))['cssVisualViewport']
        with self.reacting():
            await self.mouse(min(max(x, 0), 999) / 1000 * v['clientWidth'], min(max(y, 0), 999) / 1000 * v['clientHeight'], 2 if double else 1)
            await self.settle()
            await self._invalid()
        return f'clicked the point {x},{y}'

    async def drag(self, points):
        await self._require_page()
        v = (await self.page('Page.getLayoutMetrics'))['cssVisualViewport']
        at = [(min(max(x, 0), 999) / 1000 * v['clientWidth'], min(max(y, 0), 999) / 1000 * v['clientHeight']) for x, y in points]
        with self.reacting():
            x, y = at[0]
            await self.page('Input.dispatchMouseEvent', type='mouseMoved', x=x, y=y)
            await self.page('Input.dispatchMouseEvent', type='mousePressed', x=x, y=y, button='left', buttons=1, clickCount=1)
            for (x0, y0), (x, y) in zip(at, at[1:]):
                n = max(1, min(40, int(((x - x0) ** 2 + (y - y0) ** 2) ** 0.5 / 12)))
                for k in range(1, n + 1):
                    await self.page('Input.dispatchMouseEvent', type='mouseMoved', x=x0 + (x - x0) * k / n, y=y0 + (y - y0) * k / n, button='left', buttons=1)
            await self.page('Input.dispatchMouseEvent', type='mouseReleased', x=x, y=y, button='left', buttons=0, clickCount=1)
            await self.settle()
        return f'dragged from {points[0]} to {points[-1]}' + (f' through {len(points) - 2} points' if len(points) > 2 else '')

    async def type(self, id, text, submit=False, append=False):
        p = await self.find(id)
        name = re.sub(r'(?s)(?<=") (= "|[(]).*', '', p['label'])
        secret = ToolError('passwords are typed by the user. Use ask_user to ask them to sign in in the browser window')
        if p['type'] == 'password' and 'passwords' in self.never:
            raise secret
        if p['type'].startswith('select-'):
            raise ToolError('this is a list; use choose_option with one of its options')
        if p['type'] in ('date', 'time', 'color', 'range', 'month', 'week', 'datetime-local'):
            with self.reacting():
                await self.js(f'__agent.set({int(id)},{json.dumps(text)})')
                got = await self.js(f'__agent.value({int(id)})')
                if not got or p['type'] == 'color' and got != text.strip().lower():
                    raise ToolError(f'the {p["type"]} field did not accept "{text}"; use the form 2026-12-31 for dates, 14:30 for times and #ff0000 for colors')
                await self.settle()
                return f'set {name} to {got}'
            return f'set {name}'
        if p['type'] in ('checkbox', 'radio', 'file'):
            raise ToolError(f'{name} is not a text field')
        if not p['editable'] and (p['type'] == 'submit' or p['kind'] in ('link', 'tab', 'option', 'menuitem')):
            raise ToolError(f'{name} is not a text field')
        got = None
        with self.reacting():
            await self.mouse(p['x'], p['y'])
            await asyncio.sleep(0.05)
            f = await self.js(f'__agent.ready({int(id)},{json.dumps(append)},{json.dumps("passwords" not in self.never)})')
            if f.get('error') and not p['editable']:                 # a button that opens a field, for example a search
                await (self.glance(1) if self.quick else self.settle(2))
                f = await self.js(f'__agent.ready({int(id)},{json.dumps(append)},{json.dumps("passwords" not in self.never)})')
            if f.get('error') == 'password':
                raise secret
            if f.get('error'):
                raise ToolError(f'{name}: ' + {'gone': 'the field disappeared after the click. Look at the current screen', 'read-only': 'this field cannot be changed'}.get(f['error'], 'this is not a text field'))
            if f['rich']:                                            # editors follow real keys only
                await self.key('ctrl+end' if append else 'ctrl+a')
            if not append and not text:
                await self.key('delete')
            if text:
                await self.page('Input.insertText', text=text)
            await asyncio.sleep(0.05)
            got = await self.js(f'__agent.value({f["id"]})')
            if submit:
                await self.key('enter')
            await self.settle()
            await self._invalid()
        same = got is None or append or ' '.join(got.split()) == ' '.join(text.split())
        if p['type'] == 'password' or f.get('secret'):
            return f'typed the password into {name}' + (' and pressed Enter' if submit else '')
        return f'typed "{text[:80]}" into {name}' + (' and pressed Enter' if submit else '') + ('' if same else f' (the field now shows "{got[:60]}")')

    async def key(self, spec):
        mods, (key, vk, text) = parse_key(spec)
        bits = 0
        for bit, name, code in mods:
            bits |= bit
            await self.page('Input.dispatchKeyEvent', type='rawKeyDown', key=name, windowsVirtualKeyCode=code, modifiers=bits)
        base = PLAIN[SHIFTED.index(key)] if key in SHIFTED else key
        code = 'Space' if key == ' ' else key if len(key) > 1 else 'Key' + key.upper() if key.isalpha() and key.isascii() else 'Digit' + base if base.isdigit() else PUNCT.get(base, (0, ''))[1]
        if len(key) == 1 and (base != key or key.isupper()):
            bits |= 8
        extra = {'commands': ['selectAll']} if bits == 2 and key.lower() == 'a' else {}
        await self.page('Input.dispatchKeyEvent', type='keyDown' if text else 'rawKeyDown', key=key, code=code, windowsVirtualKeyCode=vk, modifiers=bits, text=text, unmodifiedText=text, **extra)
        await self.page('Input.dispatchKeyEvent', type='keyUp', key=key, code=code, windowsVirtualKeyCode=vk, modifiers=bits)
        for bit, name, code in reversed(mods):
            await self.page('Input.dispatchKeyEvent', type='keyUp', key=name, windowsVirtualKeyCode=code)

    async def _frame(self):
        """What press() compares: the text as judged by page.js, a grey picture, and the cells where something moves on its own."""
        s = await self.js('__agent.snap()')
        img = Image.open(io.BytesIO(base64.b64decode(await self.shot(400, 80, cursor=True)))).convert('L')
        s['size'], s['canvas'] = await self.js('[[innerWidth, innerHeight], !!document.querySelector("canvas")]')
        k = 400 / max(1, s['size'][0]) / 8
        cells = {(x, y) for l, t, w, h in s['noise'] for x in range(int(l * k) - 1, int((l + w) * k) + 2) for y in range(int(t * k) - 1, int((t + h) * k) + 2)}
        return s, img, cells

    async def press(self, keys):
        """Presses keys one after another and tells which ones changed nothing. In live mode nobody checks: the next screen shows it."""
        for k in keys:
            parse_key(k)
        dead, done = [], []
        if 'captchas' in self.never and await self.js('__agent.captchaFocused()'):
            raise ToolError('this is a CAPTCHA and you must not solve it. Use another site, or ask_user to solve it in the browser window')
        if self.quick:
            with self.reacting():
                for n, k in enumerate(keys):
                    await asyncio.sleep(self.BETWEEN if n else 0)
                    await self.key(k)
                await self.settle()
            return 'pressed ' + ', '.join(keys), []
        with self.reacting():
            await self.js('__agent.idle(true)')                      # first see what changes without any key
            noise, before = set(), await self._frame()
            for pause in (0.2, 0.3):
                await asyncio.sleep(pause)
                now = await self._frame()
                noise |= grow(changed_cells(before[1], now[1])) | now[2]
                before = now
            await self.js('__agent.idle(false)')
            for k in keys:
                if done and 'captchas' in self.never and await self.js('__agent.captchaFocused()'):
                    break
                done.append(k)
                await self.key(k)
                await asyncio.sleep(0.05)
                await self.settle(1.2)
                now = await self._frame()
                noise |= now[2]
                cells = changed_cells(before[1], now[1]) - noise
                if now[0]['size'] != before[0]['size'] and not now[0]['canvas']:    # the user changed the size of the window: pictures cannot be compared, the page itself can
                    cells, noise = {(0, 0)} if now[0]['mutations'] != before[0]['mutations'] else set(), set()
                if noise and cells and not now[0]['changed']:        # an ad may just have moved on: does the same place change again?
                    await self.js('__agent.idle(true)')
                    await asyncio.sleep(0.3)
                    later = await self._frame()
                    noise |= grow(changed_cells(now[1], later[1]))
                    await self.js('__agent.idle(false)')
                    cells, now = cells - noise, (now[0], later[1], later[2])
                unsure = len(noise) > 0.4 * (now[1].width // 8) * (now[1].height // 8)
                if not cells and not now[0]['changed'] and now[0]['url'] == before[0]['url'] and not unsure:
                    dead.append(k)
                before = now
        return 'pressed ' + ', '.join(done), dead

    async def scroll(self, direction, pages=1):
        moved = await self.js(f'__agent.scroll({json.dumps(direction)},{float(pages)})')
        await self.settle(2)
        return f'scrolled {direction}' + (' in a box on the page' if moved == 2 else '') if moved else f'cannot scroll {direction} any further'

    async def choose(self, id, option):
        r = {'ok': option}
        with self.reacting():
            r = await self.js(f'__agent.choose({int(id)},{json.dumps(option)})')
            if r.get('error'):
                raise ToolError(r['error'])
            await self.settle()
        return f'chose "{r["ok"]}"'

    async def back(self):
        h = await self.page('Page.getNavigationHistory')
        if h['currentIndex'] < 1:
            raise ToolError('there is no earlier page in this tab')
        entry = h['entries'][h['currentIndex'] - 1]['id']
        with self.reacting():
            await self.page('Page.navigateToHistoryEntry', entryId=entry)
            for _ in range(80):
                try:
                    h = await self.page('Page.getNavigationHistory')
                    if h['entries'][h['currentIndex']]['id'] == entry:
                        break
                except ToolError as e:
                    if not re.search(SWAPPED, str(e)):
                        raise
                await asyncio.sleep(0.1)
            else:
                raise ToolError('the earlier page did not load')
            await self.settle(8)
        return 'went back'

    async def tab(self, number, close=False):
        await self._sync()
        if not 1 <= number <= len(self.order):
            raise ToolError(f'there are {len(self.order)} tabs')
        t = self.order[number - 1]
        if close:
            if len(self.order) == 1:                                 # Chrome itself would end with its last tab
                await (self._window() if self._context() else self.send('Target.createTarget', url='about:blank', background=True))
            await self.send('Target.closeTarget', targetId=t)
            for _ in range(20):
                await asyncio.sleep(0.1)
                if t not in [i['targetId'] for i in (await self.send('Target.getTargets'))['targetInfos']]:
                    break
            else:
                await self._sync()
                raise ToolError(f'tab {number} did not close' + ('; it asks for an answer first' if self.dialog else ''))
            await self._sync()
        else:
            self.current = t                                         # not activated in the window: that would raise it
            await self._wake()
        return f'{"closed" if close else "switched to"} tab {number}'

    async def read(self):
        return await self.js('__agent.read()', timeout=20)

    async def answer_dialog(self, accept, text=''):
        if not self.dialog:
            raise ToolError('no dialog is open')
        d = self.dialog
        self._no_dialog()
        await self.send('Page.handleJavaScriptDialog', d['session'], accept=accept, promptText=text or d['default'])
        await self.settle()
        return ('accepted' if accept else 'dismissed') + ' the box'

    async def close(self):
        if self.ws:
            if not self.reader.done():
                self._remember_place()
            try:
                await self.send('Browser.close', timeout=3)
            except Exception:
                pass
            try:
                await self.ws.close()
            except Exception:
                pass
        if self.proc:
            try:
                await asyncio.to_thread(self.proc.wait, 5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.reader:
            self.reader.cancel()
        self.ws = self.reader = self.proc = None
