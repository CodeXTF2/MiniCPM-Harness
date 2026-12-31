"""python -m harness.tests.paint_check OUT_DIR   Draws in a Paint window of its own (closed again at the end) while the window changes places.
Not run by pytest: it opens a window on the real desktop for about 30 seconds."""
import asyncio, base64, ctypes, math, os, subprocess, sys, threading, time
from ctypes import wintypes as W
os.environ['CUA_TEST'] = '1'
from ..browser import ToolError
from ..desktop import Desktop
u = ctypes.WinDLL('user32'); u.GetForegroundWindow.restype = W.HWND; u.SetForegroundWindow.argtypes = [W.HWND]
front, log, t0, on = u.GetForegroundWindow, [], time.time(), True
def pid_of(h): p = W.DWORD(); u.GetWindowThreadProcessId(W.HWND(h), ctypes.byref(p)); return p.value
def watch():
    last = None
    while on:
        if (h := front()) != last: log.append((round(time.time() - t0, 2), h)); last = h
        time.sleep(.004)


async def main():
    global on
    out, me, d, ok = sys.argv[1], front(), Desktop(), []
    def check(name, good, more=''): ok.append(bool(good)); print('ok  ' if good else 'FAIL', name, more, flush=True)
    if (await d.raw('user.idle')) and any(w['exe'].lower() == 'mspaint.exe' for w in await d.windows()): print('Paint is already open; not touching it'); await d.close(); return
    threading.Thread(target=watch, daemon=True).start()
    async def moving():                                              # the user keeps moving the mouse; quiet() would wait for a pause, so it is told not to
        while on: await d.raw('test.user'); await asyncio.sleep(.05)
    pid = None
    try:
        import harness.desktop as mod; mod.PAUSE_MS = 0
        m = asyncio.create_task(moving())
        await d.open_app('mspaint'); s = await d.look(); w = d.window; pid = pid_of(w); await asyncio.sleep(.6)
        check('focus stays with the user although the mouse moves: opening', front() == me, f'front {front()} user {me} paint {w}')
        find = lambda t: next(i for i, e in d.seen.items() if e.get('title') == t and e['kind'] in ('button', 'radio'))
        await d.click(find('Oval')); s = await d.look()
        check('choosing a tool stays in the app', d.window == w and 'PopupHost' not in s['head'], s['head'])
        n = len(d.seen); 
        try: await d.click(find('Size')); s = await d.look(); check('a fly-out is part of the app', d.window == w, f'{n} -> {len(d.seen)} controls')
        except ToolError as e: check('a fly-out is part of the app', False, str(e))
        check('focus still with the user', front() == me)
        ring = lambda x, y, rx, ry, a, b, n=24: [(int(x + rx * math.cos(math.radians(a + (b - a) * i / n))), int(y + ry * math.sin(math.radians(a + (b - a) * i / n)))) for i in range(n + 1)]
        async def draw(p):
            try: await d.drag(p); return 'drawn'
            except ToolError as e:
                if not str(e).startswith('covered'): return str(e)
                await d.lift(); await d.drag(p); return 'drawn after lifting'
        await d.click(find('Oval')); await d.look()
        r = await draw([(380, 330), (620, 800)]); await asyncio.sleep(.3); check('oval from behind', 'drawn' in r and front() == me, f'{r}, front {front()}')
        await d.look(); await d.click(find('Pencil'))
        await d.raw('test.user', want=1); u.SetForegroundWindow(w); await d.raw('window.front', window=w); await d.raw('test.user', want=1); await asyncio.sleep(.5)
        check('the user brings Paint to the front and it stays', front() == w)
        r = await draw(ring(500, 600, 60, 90, 20, 160)); check('mouth with Paint in front', 'drawn' in r and front() == w, r)
        await d.raw('test.user', want=1); await d.raw('window.front', window=me); await asyncio.sleep(.4)
        check('the user goes back to their window and it stays', front() == me)
        a = await draw(ring(455, 500, 8, 14, 0, 360, 10)); b = await draw(ring(545, 500, 8, 14, 0, 360, 10)); await asyncio.sleep(.3)
        check('eyes from behind again', 'drawn' in a and 'drawn' in b and front() == me, f'{a}, {b}')
        # the user plays with the window while the agent goes on working
        u.ShowWindow.argtypes = [W.HWND, ctypes.c_int]; u.GetWindow.argtypes = [W.HWND, W.UINT]; u.GetWindow.restype = W.HWND; u.IsIconic.argtypes = [W.HWND]
        async def user(what):
            await d.raw('test.user', want=1, **({} if what == 'open' else {'window': w if what == 'minimise' else me}))     # Alt+Tab, or a click on that window
            if what == 'minimise': u.ShowWindow(w, 6)
            elif what == 'open': u.ShowWindow(w, 9) if u.IsIconic(w) else None; await d.raw('window.front', window=w)
            elif what == 'away': await d.raw('window.front', window=me)
            if what == 'open': await d.raw('test.user', want=1)
        x, marks = 0, []
        for what in ('minimise', 'open', 'minimise', 'away', 'open', 'away', 'minimise', 'away', 'away', 'open', 'minimise', 'minimise', 'open', 'away'):
            stroke = asyncio.create_task(draw(where := [(260 + 60 * x, 820), (290 + 60 * x, 860)] if x < 8 else [((215, 260, 305, 670, 715, 760)[x - 8], 330), ((215, 260, 305, 670, 715, 760)[x - 8] + 25, 370)])); marks.append(where); await asyncio.sleep(.12 * (x % 3)); await user(what); x += 1
            r = await stroke; await asyncio.sleep(1.1); want = w if what == 'open' else me; f = front()
            check(f'user: {what} while a stroke is made', 'drawn' in r and (f == want or what == 'minimise' and f != w), f'{r}, front ' + ('paint' if f == w else 'user' if f == me else str(f)))
            if f != me and what == 'minimise': await user('away')
        s = await d.look(); check('still in Paint', d.window == w, s['head'])
        from PIL import Image; import io
        img = Image.open(io.BytesIO(base64.b64decode(s['b64']))).convert('L'); W_, H_ = img.size
        spots = [img.crop((int(a[0] * W_ / 1000), int(a[1] * H_ / 1000), int(b[0] * W_ / 1000), int(b[1] * H_ / 1000))).tobytes() for a, b in marks]
        there = [max(p) > 240 and min(p) < 215 for p in spots]       # a line, thin and pale when the picture is made smaller, on the white canvas
        check('every stroke is on the canvas', all(there), str(there)); open(out + '/smiley.jpg', 'wb').write(base64.b64decode(s['b64']))
        m.cancel()
    finally:
        on = False
        if pid: subprocess.run(['taskkill', '/f', '/pid', str(pid)], capture_output=True)
        await d.close()
    print('focus changes:', [(t, 'user' if h == me else 'PAINT' if h == w else h) for t, h in log]); print(sum(ok), 'of', len(ok))

if __name__ == '__main__': asyncio.run(main())
