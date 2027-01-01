"""Windows apps, through cua-helper.exe.

Normally works in the background: the app is an ordinary window behind the user's windows. The real mouse and keyboard are not touched.
With `real` set (only after the user agreed) it uses the real mouse and keyboard, and waits while the user is using them."""
import asyncio, base64, io, json, os, re, subprocess
from pathlib import Path
from PIL import Image, ImageChops
from .browser import ToolError, picture, picture_change
from .rules import NEVER
from .server import DATA, ROOT

HELPER = Path(os.environ.get('CUA_HELPER') or ROOT / 'helper/bin/cua-helper.exe')
TITLE = 'MiniCPM Agent'
ROLES = {'AXButton': 'button', 'AXMenuButton': 'button', 'AXTextField': 'input', 'AXTextArea': 'textarea', 'AXLink': 'link', 'AXCheckBox': 'checkbox', 'AXRadioButton': 'radio', 'AXComboBox': 'select',
         'AXSlider': 'slider', 'AXIncrementor': 'number', 'AXMenuItem': 'menuitem', 'AXTab': 'tab', 'AXRow': 'row', 'AXCell': 'cell', 'AXImage': 'image', 'AXStaticText': 'text', 'AXSecureTextField': 'password'}
IDLE_MS = 2500
LOOKS = {'user.idle', 'observe', 'screenshot', 'bg.active', 'bg.list', 'bg.shot', 'bg.ready', 'window.front'}      # change nothing in the app, so they can be asked again
REFUSED = re.compile(r'\b(cmd|command prompt|powershell|pwsh|terminal|wsl|ubuntu|debian|registry editor|regedit|run|git bash|cygwin|computer management|group policy)\b', re.I)
REFUSED_EXE = {'cmd.exe', 'powershell.exe', 'pwsh.exe', 'windowsterminal.exe', 'conhost.exe', 'openconsole.exe', 'regedit.exe', 'mintty.exe', 'wezterm-gui.exe', 'alacritty.exe', 'mmc.exe'}


class Desktop:
    kind, quick = 'desktop', False                                   # quick: live mode, as in browser.py
    delay, hurry = staticmethod(lambda: None), None
    never = frozenset(NEVER)                                         # what stays blocked here, from prompt.md

    def __init__(self, dry=False, status=lambda s: None):
        self.dry, self.status = dry, status
        self.proc = self.reader = None
        self.n, self.waiting, self.window, self.pid, self.seen = 0, {}, None, 0, {}
        self.frame, self.real, self.field = None, False, None         # field: centre of the text box used last

    async def start(self):
        if self.proc and self.proc.poll() is None:
            return
        env = {**os.environ, 'CUA_OWN_TITLE': TITLE, **({'CUA_DRY_RUN': '1'} if self.dry else {}), **({} if 'command windows' in self.never else {'CUA_TERMINALS': '1'})}
        # Not tied to our lifetime by force: when our end of the pipe closes it ends by itself.
        self.proc = subprocess.Popen([str(HELPER)], creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(DATA / 'helper.log', 'ab'), env=env)
        self.waiting = {}
        self.reader = asyncio.create_task(self._read(self.proc, self.waiting))

    async def _read(self, proc, waiting):
        """waiting: the requests to this helper. One that is started after it has its own."""
        while line := await asyncio.to_thread(proc.stdout.readline):
            try:
                m = json.loads(line)
            except ValueError:                                       # cut off when it stopped
                continue
            f = waiting.pop(m.get('id'), None)
            if f and not f.done():
                f.set_result(m)
        await asyncio.to_thread(proc.wait)                           # so that start() sees that it is gone
        for f in waiting.values():
            f.done() or f.set_result(None)

    async def raw(self, op, timeout=15, **args):
        for again in (False, True):
            await self.start()
            self.n += 1
            f = self.waiting[self.n] = asyncio.get_running_loop().create_future()
            try:
                self.proc.stdin.write((json.dumps({'id': self.n, 'op': op, **args}) + '\n').encode())
                self.proc.stdin.flush()
            except OSError:                                          # it stopped just now; the reader answers with None
                pass
            try:
                m = await asyncio.wait_for(f, timeout)
            except asyncio.TimeoutError:
                raise ToolError(f'Windows did not respond ({op})') from None
            if m or again or op not in LOOKS:
                break
        if not m:
            raise ToolError('the desktop helper stopped during this action and is started again. Look at the screen: the action may or may not have worked')
        if not m['ok']:
            raise ToolError(m['error'])
        return m['result']

    async def send(self, op, **args):
        """An action with the real mouse or keyboard. Waits while the user types to us or works in another window, then returns to the app being used."""
        told = False
        for _ in range(1200):
            if not self.dry:
                u = await self.raw('user.idle')
                if u['ms'] < IDLE_MS and self.window and u['window'] != self.window:
                    told = told or self.status('waiting: you are using another window') or True
                    await asyncio.sleep(0.5)
                    continue
                if self.window and u['window'] != self.window:
                    try:
                        await self.raw('window.front', window=self.window)
                    except ToolError:
                        self.window = None
                        raise ToolError('the app window was closed; open the app again') from None
            try:
                return await self.raw(op, **args)
            except ToolError as e:
                if not str(e).startswith('user_typing'):
                    raise
                told = told or self.status('waiting: you are typing') or True
                await asyncio.sleep(0.4)
        raise ToolError('the user kept using the computer; ask them when to continue')

    async def quiet(self, op, **args):
        """An action in the background. An app may hold the focus for an instant, so the helper does it between two strokes of the user's keys (Own.Gap)."""
        try:
            return await self.raw(op, **args)
        except ToolError as e:                                       # a message box closed in the meantime: go on in the app itself
            if not str(e).startswith(('window_gone', 'minimized')) or not self.window or 'element' in args and str(e).startswith('window_gone') or op == 'bg.open':
                raise                                                # minimised by the user in the meantime: follow() opens it again behind their windows
            await self.follow()
            return await self.raw(op, **args | {'window': self.window})

    async def settle(self):
        if self.hurry is not None:
            return await asyncio.sleep(self.hurry)
        fixed = self.delay() if self.quick else None
        await asyncio.sleep(fixed if fixed is not None else 0.2 if self.quick else 0.45)
        if self.dry:
            return
        if self.real:
            self.window = (await self.raw('user.idle'))['window']    # dialogs and new windows of the app become the target
        else:
            await self.follow()

    async def same_page(self):
        before = self.window
        if self.real:
            self.window = (await self.raw('user.idle'))['window']
        else:
            await self.follow()
        return self.window == before

    async def pause(self, n):
        await asyncio.sleep(min(8, 2 ** (n - 1)))

    async def follow(self):
        w = await self.raw('bg.active', window=self.window, pid=self.pid)
        if self.refused(w):
            raise ToolError('command windows are not used')
        self.window, self.pid = w['window'], w['pid']
        if w['minimized']:
            await self.quiet('bg.ready', window=self.window)
        return w

    async def windows(self):
        return [w for w in await self.raw('bg.list') if not self.refused(w) and TITLE not in w['title']]

    async def look(self):
        if self.real:
            o, s = await self.raw('observe', max_elements=140, budget_ms=900), await self.raw('screenshot', max_width=1280, quality=0.7)
        else:
            if not self.window:
                raise ToolError('no app is open; use open_app')
            await self.follow()
            o = await self.raw('observe', window=self.window, max_elements=140, budget_ms=900)
            try:
                s = await self.raw('bg.shot', window=self.window, max_width=1120, quality=0.7)
            except ToolError:
                s = {'image_base64': None, 'screen_frame': o['window']['frame']}
        self.frame, self.seen = s['screen_frame'], {}
        lines, controls = [], 0
        for e in o['elements']:
            i = int(e['id'][1:])
            role = ROLES.get(e['role'], 'text')
            self.seen[i] = e | {'kind': role}
            if role == 'text':
                lines.append(e.get('title') or e.get('value') or '')
            else:
                controls += 1
                lines.append(f'[{i}] {role} "{e.get("title", "")}"' + (f' = "{e["value"]}"' if e.get('value') else ''))
        mode = 'real mouse and keyboard' if self.real else 'in the background'
        return {'head': f'DESKTOP APP ({mode}): {o["app"]["name"]}, window "{o["window"]["title"]}"', 'text': '\n'.join(lines)[:7000], 'url': f'app:{o["app"]["name"]}/{o["window"]["title"]}',
                'visual': True, 'b64': s['image_base64'], 'thumb': picture(base64.b64decode(s['image_base64'])) if s['image_base64'] else None}

    def refused(self, w):
        return 'command windows' in self.never and w['exe'].lower() in REFUSED_EXE

    def take_events(self):
        return []

    async def open_app(self, name):
        if 'command windows' in self.never and REFUSED.search(name):
            raise ToolError('command windows and system tools are not allowed. Use another way')
        if not self.real:
            for again in (False, True):
                w = await self.quiet('bg.open', name=name, timeout=25)
                if self.refused(w):
                    raise ToolError('command windows are not used')
                self.window, self.pid, self.field = w['window'], w['pid'], None
                try:
                    await self.settle()
                    break
                except ToolError as e:                               # some apps replace their first window while they start: take the one that is there now
                    if again or not str(e).startswith('window_gone'):
                        raise
            last, end = None, asyncio.get_running_loop().time() + 5  # a starting app shows its controls bit by bit
            while not self.dry and asyncio.get_running_loop().time() < end:
                now = len((await self.raw('observe', window=self.window, max_elements=140, budget_ms=900))['elements'])
                if now == last and now > 3:
                    break
                last = now
                await asyncio.sleep(0.35)
            return f'opened {w["app"]} in the background'
        self.window = None
        r = await self.send('app.open', name=name)
        if r.get('behind'):
            raise ToolError(f'{name} opened behind another window')
        await asyncio.sleep(0.8)
        await self.settle()
        return f'opened {r["resolved"]["name"]}'

    async def use_window(self, w):
        """Works in a window that is already open, one of windows(). It stays where it is; a minimised one is shown behind the others."""
        if self.refused(w):
            raise ToolError('command windows are not used')
        self.window, self.pid, self.field = w['window'], w['pid'], None
        if self.real:
            await self.raw('window.front', window=self.window)
        else:
            await self.follow()
        return f'now in {w["app"]}, window "{w["title"][:80]}"'

    @staticmethod
    def _text(o):
        return [(e.get('title'), e.get('value')) for e in o['elements']]

    def _at(self, id):
        if id not in self.seen:
            raise ToolError(f'[{id}] is not on the current screen')
        return self.seen[id]

    async def find(self, id):
        e = self._at(id)
        return {'label': f'{e["kind"]} "{e.get("title", "")}"', 'kind': e['kind'], 'type': 'password' if e['kind'] == 'password' else '', 'editable': e['kind'] in ('input', 'textarea')}

    async def click(self, id, double=False, right=False):
        e = self._at(id)
        x, y, w, h = e['frame']
        if not self.real:
            await self.quiet('bg.click', window=self.window, element=f'e{id}', double=int(double), right=int(right))
            await self.settle()
            return f'clicked {e["kind"]} "{e.get("title", "")}"'
        await self.send('mouse.double_click' if double else 'mouse.right_click' if right else 'mouse.click', x=x + w / 2, y=y + h / 2)
        await self.settle()
        return f'clicked {e["kind"]} "{e.get("title", "")}"'

    async def click_at(self, x, y, double=False):
        fx, fy, fw, fh = self.frame
        px, py = fx + min(max(x, 0), 999) / 1000 * fw, fy + min(max(y, 0), 999) / 1000 * fh
        if self.real:
            await self.send('mouse.double_click' if double else 'mouse.click', x=px, y=py)
        else:
            await self.quiet('bg.click', window=self.window, x=px, y=py, double=int(double))
        await self.settle()
        return f'clicked the point {x},{y}'

    async def drag(self, points):
        fx, fy, fw, fh = self.frame
        px = [[fx + min(max(x, 0), 999) / 1000 * fw, fy + min(max(y, 0), 999) / 1000 * fh] for x, y in points]
        if self.real:
            raise ToolError('dragging works only without the real mouse; call open_app again for that')
        for again in (False, True):
            before = await self._spot(px)
            await self.quiet('bg.drag', window=self.window, points=px, timeout=30)
            await self.settle()
            after = await self._spot(px)
            if before is None or after is None or before.size != after.size or ImageChops.difference(before, after).point(lambda v: 255 if v > 30 else 0).getbbox():
                break                                                # else the stroke was lost, for example because the window was minimised just then
        return f'dragged from {points[0]} to {points[-1]}' + (f' through {len(points) - 2} points' if len(points) > 2 else '')

    async def _spot(self, px):
        """The part of the window around some points, as a grey picture."""
        try:
            s = await self.raw('bg.shot', window=self.window, max_width=2560, quality=0.9)
        except ToolError:
            return None
        img, (fx, fy, fw, fh) = Image.open(io.BytesIO(base64.b64decode(s['image_base64']))).convert('L'), s['screen_frame']
        k, xs, ys = img.width / fw, [p[0] - fx for p in px], [p[1] - fy for p in px]
        return img.crop([int(max(0, v)) for v in (min(xs) * k - 6, min(ys) * k - 6, max(xs) * k + 6, max(ys) * k + 6)])

    async def lift(self):
        """Lets the app come up for the moment of a stroke, without the focus, until rest(). Only after the user agreed."""
        await self.raw('bg.raise', window=self.window)

    async def type(self, id, text, submit=False, append=False):
        if (e := self._at(id))['kind'] == 'password' and 'passwords' in self.never:
            raise ToolError('passwords are typed by the user; use ask_user')
        x, y, w, h = e['frame']
        self.field = (x + w / 2, y + h / 2)
        if not self.real:
            r = await self.quiet('bg.type', window=self.window, element=f'e{id}', text=text, append=int(append), timeout=60)
            if submit:
                await self.quiet('bg.keys', window=self.window, keys='enter')
            await self.settle()
            if r.get('accepted') is False:
                raise ToolError(f'the field did not take the text (it now holds "{(r.get("value") or "")[:80]}"). Click it first, or call use_real_mouse if the app ignores background input')
            if e['kind'] == 'password':
                return 'typed the password' + (' and pressed Enter' if submit else '')
            return f'typed "{text[:80]}" into {e["kind"]} "{e.get("title", "")}"' + (' and pressed Enter' if submit else '')
        await self.send('mouse.click', x=x + w / 2, y=y + h / 2)
        if not append:
            await self.send('key.press', keys='ctrl+a')
        await self.send('key.type', text=text) if text else await self.send('key.press', keys='del')
        if submit:
            await self.send('key.press', keys='enter')
        await self.settle()
        return f'typed "{text[:80]}" into {e["kind"]} "{e.get("title", "")}"' + (' and pressed Enter' if submit else '')

    async def press(self, keys):
        """Presses keys one after another and tells which ones changed nothing. In live mode nobody checks, the next screen shows it, except right after typing: see below."""
        if self.quick and not self.real and not self.field:
            for k in keys:
                await self.quiet('bg.keys', window=self.window, keys=k)
            await self.settle()
            return 'pressed ' + ', '.join(keys), []
        text, dead = await self._press(keys)
        if not self.real and self.field and len(dead) == len(keys):   # the text box has no focus of its own yet: a click gives it
            await self.quiet('bg.click', window=self.window, x=self.field[0], y=self.field[1])
            await asyncio.sleep(0.4)
            text, dead = await self._press(keys)
        if len(dead) < len(keys):
            self.field = None                                        # keys arrive
        return text, dead

    async def _press(self, keys):
        dead = []
        shot = lambda: self.raw('screenshot', max_width=400, quality=0.5) if self.real else self.raw('bg.shot', window=self.window, max_width=400, quality=0.5)
        text = self._text(await self.raw('observe', max_elements=140, budget_ms=500, **({} if self.real else {'window': self.window})))
        before = picture(base64.b64decode((await shot())['image_base64']))
        for k in keys:
            await self.send('key.press', keys=k) if self.real else await self.quiet('bg.keys', window=self.window, keys=k)
            await self.settle()
            now = picture(base64.b64decode((await shot())['image_base64']))
            was, text = text, self._text(await self.raw('observe', max_elements=140, budget_ms=500, **({} if self.real else {'window': self.window})))
            if text == was and picture_change(before, now) < 0.0008:
                dead.append(k)
            before = now
        return 'pressed ' + ', '.join(keys), dead

    async def scroll(self, direction, pages=1):
        if not self.real:
            await self.quiet('bg.scroll', window=self.window, direction=direction, pages=pages)
        elif direction in ('top', 'bottom'):
            await self.send('key.press', keys='ctrl+home' if direction == 'top' else 'ctrl+end')
        else:
            x, y, w, h = self.frame
            await self.send('mouse.scroll', direction=direction, amount=max(1, min(60, int(15 * pages))), x=x + w / 2, y=y + h / 2)
        await self.settle()
        return f'scrolled {direction}'

    async def read(self):
        o = await self.raw('observe', max_elements=1000, budget_ms=1000, **({} if self.real else {'window': self.window}))
        return '\n'.join(e.get('title') or e.get('value') or '' for e in o['elements'])

    async def show(self):
        if not self.window:
            raise ToolError('no app is open')
        await self.raw('window.front', window=self.window)

    async def rest(self):
        """Work is over. The apps stay open, behind the user's windows."""
        if self.proc and self.proc.poll() is None and not self.dry and not self.real:
            await self.raw('bg.release')

    async def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                await self.rest()
            except ToolError:
                pass
            self.proc.stdin.close()
            try:
                await asyncio.to_thread(self.proc.wait, 5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
