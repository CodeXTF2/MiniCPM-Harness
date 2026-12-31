"""Runs the browser control against small local pages, in one real Chrome window that stays behind the windows of the user."""
import asyncio, base64, ctypes, io, json, re, threading, time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import pytest, pytest_asyncio
from PIL import Image
from harness import browser as B
from harness.browser import Browser, ToolError, parse_key

pytestmark = pytest.mark.asyncio(loop_scope='session')
PAGES = Path(__file__).parent / 'pages'
stop = threading.Event()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a):
        super().__init__(*a, directory=str(PAGES))

    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/hang':
            return stop.wait(60)
        if path in ('/late', '/slow', '/file.txt', '/locked.html'):
            time.sleep(int(self.path.split('ms=')[1]) / 1000 if 'ms=' in self.path else 1.5 if path == '/slow' else 0)
            body = {'/late': 'late words', '/slow': '<title>Slow</title>slow words', '/file.txt': 'data' * 100, '/locked.html': (PAGES / 'plain.html').read_text()}[path].encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain' if path in ('/late', '/file.txt') else 'text/html')
            if path == '/locked.html':
                self.send_header('Content-Security-Policy', "require-trusted-types-for 'script'")
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        super().do_GET()

    def log_message(self, *a):
        pass


@pytest.fixture(scope='session')
def url():
    srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_port}/'
    stop.set()
    srv.shutdown()


@pytest_asyncio.fixture(scope='session', loop_scope='session')
async def chrome(tmp_path_factory):
    d = tmp_path_factory.mktemp('chrome')
    b = Browser(profile=d / 'profile', downloads=d / 'downloads')
    b.jumps = []
    threading.Thread(target=watch_foreground, args=(b,), daemon=True).start()
    await b.start()
    yield b
    await b.close()


def watch_foreground(b):
    """Notes when the window comes to the front although the user did not touch mouse or keyboard just before."""
    last = (ctypes.c_uint * 2)(8, 0)
    pid, before = ctypes.c_ulong(), None
    while not stop.is_set():
        h = B.user32.GetForegroundWindow()
        if h != before:
            B.user32.GetWindowThreadProcessId(B.wintypes.HWND(h), ctypes.byref(pid))
            B.user32.GetLastInputInfo(ctypes.byref(last))
            if h and pid.value == b.pid:
                b.jumps.append((ctypes.windll.kernel32.GetTickCount() - last[1]) & 0xffffffff)
        before = h
        time.sleep(0.002)


def back_behind(b, w):
    """Out of the taskbar and behind everything. Windows may give the window the focus here; that is the test's doing, not the agent's."""
    us, jumps = B.user32.GetForegroundWindow(), list(b.jumps)
    B.user32.ShowWindow(w, B.RESTORED)
    B.user32.SetWindowPos(w, B.BOTTOM, 0, 0, 0, 0, B.NOSIZE | B.NOMOVE | B.NOACTIVATE)
    time.sleep(0.1)
    if us != w:
        B.hand_over(us)
    time.sleep(0.05)
    b.jumps[:] = jumps


def rectangle(b):
    r = B.wintypes.RECT()
    with B.real_pixels():
        B.user32.GetWindowRect(B.chrome_windows(b.pid)[0], ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


@pytest_asyncio.fixture(loop_scope='session')
async def b(chrome):
    await chrome.start()
    if chrome.dialog:
        await chrome.answer_dialog(True)
    await chrome._sync()
    while len(chrome.order) > 1:
        await chrome.tab(len(chrome.order), close=True)
    chrome.take_events()
    yield chrome


async def open_(b, url):
    await b.open_url(url)
    return await b.look()


def ident(look, what):
    m = re.search(r'\[(\d+)\] ' + re.escape(what), look['text'])
    assert m, f'{what} is not in:\n{look["text"]}'
    return int(m[1])


async def click(b, what, **k):
    r = await b.click(ident(await b.look(), what), **k)
    return r, await b.look()


# ── starting ──
async def test_draws_behind_and_minimized(b, url):
    window = B.chrome_windows(b.pid)[0]
    assert not B.user32.IsIconic(window)
    for minimized in (False, True):
        if minimized:
            B.user32.ShowWindow(window, B.MINIMIZED)
        await open_(b, url + 'game.html?ad')
        r = await b.page('Runtime.evaluate', awaitPromise=True, returnByValue=True, expression='new Promise(r=>{let n=0,t=performance.now();(function f(){n++;performance.now()-t<500?requestAnimationFrame(f):r([n,innerWidth,innerHeight,document.visibilityState])})()})')
        frames, w, h, state = r['result']['value']
        assert frames > 10 and w > 1000 and h > 600 and state == 'visible'
        t = time.time()
        await b.shot()
        assert time.time() - t < 0.5
        s = await open_(b, url + 'links.html')
        await b.click(ident(s, 'link "new tab page"'))
        assert 'Second page' in (await b.look())['text']
        await b.tab(2, close=True)
        assert bool(B.user32.IsIconic(window)) == minimized
    back_behind(b, window)


# ── forms ──
async def test_form(b, url):
    s = await open_(b, url + 'form.html')
    for line in ('[1] input "Full name"', 'input "Email"', 'textarea "Comment"', 'checkbox "I accept the terms" (not checked)', 'link "terms"', 'radio "Small" (checked)', 'radio "Large" (not checked)',
                 'select "Country" = "Germany" options: Germany | Singapore', 'date "Day"', 'password "Password"', 'button "Unavailable" (disabled)', 'input "Code" = "fixed" (read-only)'):
        assert line in s['text']
    assert s['text'].count('accept') == 1 and s['text'].count('Small') == 1        # label texts are not repeated
    assert await b.type(ident(s, 'input "Full name"'), 'Ann Lee') == 'typed "Ann Lee" into input "Full name"'
    await b.type(ident(s, 'input "Full name"'), '!', append=True)
    await b.type(ident(s, 'textarea'), 'one\ntwo')
    assert 'now (checked)' in await b.click(ident(s, 'checkbox'))
    await b.click(ident(s, 'radio "Large"'))
    assert await b.choose(ident(s, 'select'), 'singapore') == 'chose "Singapore"'
    assert 'to 2026-12-31' in await b.type(ident(s, 'date'), '2026-12-31')
    for bad, words in ((b.type(ident(s, 'link "terms"'), 'x'), 'not a text field'), (b.type(ident(s, 'date'), 'tomorrow'), '2026-12-31'), (b.type(ident(s, 'password'), 'x'), 'typed by the user'), (b.click(ident(s, 'button "Unavailable"')), 'disabled'), (b.choose(ident(s, 'select'), 'Mars'), 'Germany | Singapore'),
                       (b.choose(ident(s, 'select'), 'Atlantis'), 'disabled'), (b.type(ident(s, 'input "Code"'), 'x'), 'cannot be changed'), (b.type(ident(s, 'button "Send'), 'x'), 'not a text field'), (b.click(ident(s, 'select')), 'choose_option')):
        with pytest.raises(ToolError, match=words):
            await bad
    await b.type(ident(s, 'date'), '2026-12-31')
    await b.click(ident(s, 'button "Send order"'))                    # the required email is empty
    assert any('not sent. Email' in e for e in b.take_events())
    assert 'pressed Enter' in await b.type(ident(s, 'input "Email"'), 'a@b.co', submit=True)
    out = (await b.look())['text']
    assert 'sent name=Ann+Lee%21&mail=a%40b.co&comment=one%0Atwo&terms=on&size=l&country=Singapore&day=2026-12-31&pw=' in out


async def test_choice_that_opens_a_dialog(b, url):
    s = await open_(b, url + 'form.html')
    assert 'chose' in await b.choose(ident(s, 'select'), 'Alertia')
    assert 'chosen' in (await b.look())['text']
    await b.answer_dialog(True)


# ── links, tabs, history ──
async def test_links_and_tabs(b, url):
    s = await open_(b, url + 'links.html')
    assert re.search(r'Read the \[\d+\] link "second page" or the \[\d+\] link "new tab page" today\.', s['text'])
    assert s['text'].count('Card title') == 1 and 'invisible' not in s['text'] and 'never' not in s['text'] and 'drawn' in s['text']
    await b.click(ident(s, 'link "new tab page"'))
    s = await b.look()
    assert 'Second page' in s['text'] and 'Tabs: 1 "Links" · 2* "Second"' in s['head']
    assert 'a new tab opened and is now shown' in b.take_events()
    await b.tab(1)
    assert 'Links' in (await b.look())['text']
    await b.tab(2)
    _, s = await click(b, 'button "Close me"')
    assert s['url'].endswith('links.html') and 'the tab was closed' in b.take_events()
    for name, address in (('Popup', '?pop'), ('Other popup', '?pop2')):    # become tabs, not windows in front of the user's work
        _, s = await click(b, f'button "{name}"')
        assert s['url'].endswith(address) and len(B.chrome_windows(b.pid)) == 1
        await b.tab(2, close=True)
    with pytest.raises(ToolError, match='1 tabs'):
        await b.tab(5)
    await b.tab(1, close=True)
    assert 'empty tab' in (await b.look())['head']


async def test_back(b, url):
    await open_(b, url + 'links.html')
    _, s = await click(b, 'link "second page"')
    assert s['url'].endswith('second.html')
    await b.back()
    assert (await b.look())['url'].endswith('links.html')


async def test_slow_and_hanging_pages(b, url, monkeypatch):
    await open_(b, url + 'links.html')
    _, s = await click(b, 'link "slow page"')
    assert 'slow words' in s['text']
    await open_(b, url + 'links.html')
    monkeypatch.setattr(b, 'NAV_LIMIT', 2)
    t = time.time()
    _, s = await click(b, 'link "hanging page"')
    assert time.time() - t < 9 and 'second page' in s['text'] and any('did not answer' in e for e in b.take_events())
    with pytest.raises(ToolError, match='did not answer within 2 seconds'):
        await b.open_url(url + 'hang')
    assert 'Second page' in (await open_(b, url + 'second.html'))['text']
    with pytest.raises(ToolError, match='could not open'):
        await b.open_url('http://127.0.0.1:1/')


async def test_download(b, url):
    s = await open_(b, url + 'links.html')
    await b.click(ident(s, 'link "get the report"'))
    await asyncio.sleep(0.5)
    e = b.take_events()
    assert 'download started: report.txt' in e and any(x.startswith('download finished: report') for x in e)
    assert list(b.downloads.glob('report*.txt'))


# ── dialogs ──
async def test_dialogs(b, url):
    await open_(b, url + 'dialogs.html')
    t = time.time()
    r, s = await click(b, 'button "Alert"')
    assert time.time() - t < 3 and 'clicked' in r and 'alert box' in s['head'] and 'Hello' in s['text']
    with pytest.raises(ToolError, match='answer_dialog first'):
        await b.scroll('down')
    await b.answer_dialog(True)
    assert 'alerted' in (await b.look())['text']
    await click(b, 'button "Confirm"')
    await b.answer_dialog(False)
    assert 'no' in (await b.look())['text'].splitlines()
    for given, got in (('Zoe', 'got Zoe'), ('', 'got Bob')):
        _, s = await click(b, 'button "Prompt"')
        assert 'Suggested answer: "Bob"' in s['text']
        await b.answer_dialog(True, given)
        assert got in (await b.look())['text']
    await click(b, 'button "Late"')
    await asyncio.sleep(1)
    assert 'late' in (await b.look())['text']
    await b.answer_dialog(True)
    t = time.time()
    done, _ = await b.press(['x', 'y'])
    assert done == 'pressed x' and time.time() - t < 5
    await b.answer_dialog(True)
    with pytest.raises(ToolError, match='no dialog'):
        await b.answer_dialog(True)


# ── things in the way ──
async def test_covered(b, url):
    s = await open_(b, url + 'cover.html')
    buy, low = ident(s, 'button "Buy"'), ident(s, 'button "Low"')
    with pytest.raises(ToolError, match='covered by "We use cookies'):
        await b.click(low)
    _, s = await click(b, 'button "Open"')
    assert s['text'].startswith('ON TOP OF THE PAGE:') and 'button "No thanks"' in s['text'] and '"Buy"' not in s['text'] and 'are behind "Newsletter' in s['text']
    with pytest.raises(ToolError, match='covered by "Newsletter'):
        await b.click(buy)
    await click(b, 'button "No thanks"')
    await click(b, 'button "Accept all"')
    await b.click(low)
    assert 'low' in (await b.look())['text'].splitlines()


async def test_frames(b, url):
    s = await open_(b, url + 'frames.html')
    assert '(embedded frame "Map": contents only visible in the picture, use click_at)' in s['text']
    assert 'top of the frame' in s['text'] and 'Inside' not in s['text']  # scrolled out of its frame
    frame = "document.getElementById('f').contentDocument"
    await b.js(f"{frame}.querySelector('button').scrollIntoView()")
    s = await b.look()
    await b.click(ident(s, 'button "Inside"'))
    await b.type(ident(s, 'input "Inner field"'), 'hey')
    s = await b.look()
    assert 'button "Pressed"' in s['text'] and 'input "Inner field" = "hey"' in s['text']


async def test_widgets(b, url):
    s = await open_(b, url + 'widgets.html')
    assert 'Shadow words' in s['text'] and 'button "" (no label: icon-close)' in s['text']
    for what, words in (('button "Shadow button"', 'shadow clicked'), ('clickable "Plain div"', 'div clicked'), ('clickable "Pointer div"', 'pointer clicked')):
        assert words in (await click(b, what))[1]['text']
    assert 'now (checked)' in (await click(b, 'checkbox "Dark mode" (not checked)'))[0]
    await b.type(ident(s, 'input "Shadow field"'), 'deep')
    editor = ident(s, 'textarea "Editor" = "old text"')
    assert '(the field' not in await b.type(editor, 'new words')
    await b.type(editor, ' more', append=True)
    await b.type(ident(s, 'input "Controlled"'), 'abc')
    s = await b.look()
    assert 'input "Shadow field" = "deep"' in s['text'] and 'textarea "Editor" = "new words more"' in s['text'] and 'state=abc' in s['text']
    assert 'Pear' not in s['text']
    _, s = await click(b, 'combobox "Pick a fruit"')
    await b.click(ident(s, 'option "Pear"'))
    assert 'combobox "Pear"' in (await b.look())['text']
    await b.type(ident(s, 'button "Search the docs"'), 'query')      # the click opens the real field
    assert 'input "Real search" = "query"' in (await b.look())['text']


async def test_ids_stay(b, url):
    s = await open_(b, url + 'widgets.html')
    again = await b.look()
    assert s['text'] == again['text']
    await b.js("document.body.prepend(Object.assign(document.createElement('button'), {textContent: 'New'}))")
    assert ident(await b.look(), 'clickable "Plain div"') == ident(s, 'clickable "Plain div"')
    await b.js("document.querySelector('#p').remove()")
    with pytest.raises(ToolError, match='no longer on the page'):
        await b.click(ident(s, 'clickable "Pointer div"'))


# ── scrolling and waiting ──
async def test_long_page(b, url):
    s = await open_(b, url + 'scroll.html')
    first = ident(s, 'button "Item 1"')
    assert 'screens below' in s['head'] and 'row 1' in s['text'] and 'row 30' not in s['text'] and 'scrolls by itself, more below' in s['text']
    assert await b.scroll('down') == 'scrolled down'
    s = await b.look()
    assert 'screens above' in s['head'] and '"Item 1"' not in s['text']
    await b.js('window.scrollTo({top: 360, behavior: "instant"})')   # item 1 is now below the sticky header
    await b.click(first)
    assert 'hit 1"' in (await b.look())['head']
    await b.scroll('bottom')
    s = await b.look()
    assert 'end of page' in s['head'] and 'Item 60' in s['text'] and 'cannot scroll down' in await b.scroll('down')
    await b.scroll('top')
    await b.click_at(150, 200)
    await b.press(['pagedown', 'pagedown'])
    assert 'row 1\n' not in (await b.look())['text']


async def test_inner_scroller_and_late_content(b, url):
    s = await open_(b, url + 'app.html')
    assert 'screens below' in s['head'] and 'Post 30' not in s['text']
    await b.scroll('bottom')
    await b.scroll('down')
    assert 'Post 31' in (await b.look())['text']                      # arrived 0.9 s after the scrolling
    await open_(b, url + 'busy.html')
    assert 'late words' in (await click(b, 'button "Load"'))[1]['text']


async def test_restless_page(b, url):
    await open_(b, url + 'busy.html?1')
    for limit in (1.2, 5):
        t = time.time()
        await b.settle(limit)
        assert time.time() - t < limit + 0.3


async def test_huge_page(b, url):
    await open_(b, url + 'huge.html')
    t = time.time()
    s = await b.look()
    assert time.time() - t < 1 and 'Entry 0' in s['text'] and len(s['text']) < 9000
    assert len(await b.read()) > 50000


# ── keys ──
@pytest.mark.parametrize('kind', ['', '?canvas', '?ad', '?canvas&ad'])
async def test_game_keys(b, url, kind):
    await open_(b, url + 'game.html' + kind)
    assert await b.press(['left', 'left', 'x', 'right', 'up', 'up', 'down']) == ('pressed left, left, x, right, up, up, down', ['left', 'x', 'up'])


async def test_key_that_opens_a_page(b, url):
    await open_(b, url + 'keys.html')
    assert (await b.press(['n']))[1] == []
    assert 'Second page' in (await b.look())['text']


async def test_key_names(b, url):
    s = await open_(b, url + 'keys.html')
    first = ident(s, 'input "First"')
    await b.type(first, 'abc')
    for key, seen in (('+', 'S + Equal 187'), ('?', 'S ? Slash 191'), ('A', 'S A KeyA 65'), ('shift+b', 'S B KeyB 66'), ('5', '5 Digit5 53'), ('page down', 'PageDown PageDown 34'), ('ctrl+a', 'C a KeyA 65')):
        await b.key(key)
        assert ' '.join((await b.look())['text'].splitlines()[-1].split()) == seen
    assert 'input "First" = "abc+?AB5"' in (await b.look())['text']
    await b.key('z')
    assert 'input "First" = "z"' in (await b.look())['text']          # ctrl+a had selected everything
    await b.key('tab')
    assert 'input "Second" (focused)' in (await b.look())['text']
    await b.key('shift+tab')
    assert 'input "First" = "z" (focused)' in (await b.look())['text']
    for bad in ('hello', 'foo+a', ''):
        with pytest.raises(ToolError, match='unknown key'):
            parse_key(bad)


# ── safety and the cursor ──
async def test_captcha(b, url):
    s = await open_(b, url + 'captcha.html')
    assert s['captcha'] and 'CAPTCHA' in s['text']
    for x, y in ((150, 150), (300, 170)):
        with pytest.raises(ToolError, match='must not solve'):
            await b.mouse(x, y)
    with pytest.raises(ToolError, match='must not solve'):
        await b.click_at(200, 170)
    await b.js("document.querySelector('iframe').focus()")
    with pytest.raises(ToolError, match='must not solve'):
        await b.press(['space'])
    for kind in ('?badge', '?hidden'):
        assert not (await open_(b, url + 'captcha.html' + kind))['captcha']


async def test_lifted_rules(b, url, monkeypatch):
    monkeypatch.setattr(b, 'never', frozenset())
    await open_(b, url + 'captcha.html')
    await b.mouse(150, 150)
    s = await open_(b, url + 'form.html')
    assert 'hunter2' not in await b.type(ident(s, 'password'), 'hunter2')
    assert await b.js("document.querySelector('input[type=password]').value") == 'hunter2'


@pytest.mark.parametrize('page', ['plain.html', 'locked.html'])
async def test_cursor_overlay(b, url, page):
    s = await open_(b, url + page)
    before, pulse = await b.shot(quality=95), await b.js('__agent.pulse()')
    await b.js('__agent.cursor(200,200)')
    assert await b.js('window.__agentCursor.isConnected')
    await asyncio.sleep(0.3)
    a, z = (Image.open(io.BytesIO(base64.b64decode(x))).convert('L') for x in (before, await b.shot(quality=95)))
    assert not B.changed_cells(a, z)
    assert await b.js('__agent.pulse()') == pulse and (await b.look())['text'] == s['text']
    p = await b.find(ident(s, 'button "Target"'))
    await b.js(f'__agent.cursor({p["x"]},{p["y"]})')
    await b.click(ident(s, 'button "Target"'))
    assert 'was hit' in (await b.look())['text']


# ── crashes (last: they restart the window) ──
async def test_page_crash(b, url):
    await open_(b, url + 'second.html')
    with pytest.raises(ToolError, match='crashed'):
        await b.page('Page.crash', timeout=5)
        await b.look()
    assert 'Links' in (await open_(b, url + 'links.html'))['text']


@pytest.mark.parametrize('how', ['closed', 'killed'])
async def test_browser_gone(b, url, how):
    await open_(b, url + 'second.html')
    if how == 'killed':
        b.proc.kill()
    else:
        with pytest.raises(ToolError, match='window was closed'):
            await b.send('Browser.close')
            await b.look()
    with pytest.raises(ToolError, match='window was closed'):
        await asyncio.sleep(0.5)
        await b.look()
    await b.start()
    assert 'Links' in (await open_(b, url + 'links.html'))['text']


async def test_window_place(b):
    for saved, right in (([140, 90, 1000, 760], True), ([90000, 90000, 1000, 760], False), ('broken', False)):
        await b.close()
        b.place_file.write_text(json.dumps(saved))
        await b.start()
        assert (rectangle(b) == (140, 90, 1000, 760)) == right
    B.user32.SetWindowPos(B.chrome_windows(b.pid)[0], B.BOTTOM, 170, 120, 1010, 770, B.NOACTIVATE)    # as if the user moved it
    moved = rectangle(b)
    await b.look()
    assert rectangle(b) == moved
    await b.close()
    assert tuple(json.loads(b.place_file.read_text())) == moved


async def test_search_goes_on_after_a_captcha(b, url, monkeypatch):
    monkeypatch.setattr(b, 'ENGINES', {'A': url + 'captcha.html?q=', 'B': url + 'captcha.html?q=', 'C': url + 'second.html?q='})
    monkeypatch.setattr(b, 'captcha_at', [])
    assert await b.search('x y') == 'searched C for "x y" (A and B asked for a CAPTCHA)'
    monkeypatch.setattr(b, 'ENGINES', {'A': url})
    with pytest.raises(ToolError, match='must not solve'):
        await b.search('x')


async def test_pictures_leave_the_page_alone(b, url):
    """A picture made smaller by Chrome shrinks the page in the visible window for a moment: the window flickers."""
    await b.open_url(url + 'slide.html')
    await b.look(); await asyncio.sleep(0.5)                         # the page has arrived
    moved = []
    proc = ctypes.WINFUNCTYPE(None, *[ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_long, ctypes.c_long, ctypes.c_uint, ctypes.c_uint])(lambda *a: a[3] == 0 and moved.append(a[2]))
    B.user32.SetWinEventHook.argtypes, B.user32.SetWinEventHook.restype = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, type(proc), ctypes.c_uint, ctypes.c_uint, ctypes.c_uint], ctypes.c_void_p
    B.user32.UnhookWinEvent.argtypes, msg = [ctypes.c_void_p], B.wintypes.MSG()
    hook = B.user32.SetWinEventHook(0x800B, 0x800B, None, proc, b.pid, 0, 0)     # a window or a part of it changed its place or size
    try:
        for _ in range(3):
            await b.look()
        await b.press(['right', 'down'])
        while B.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            pass
    finally:
        B.user32.UnhookWinEvent(hook)
    assert len(moved) == len(set(moved)), len(moved)                 # a new window settles once; shrinking and growing back is at least two changes


async def test_new_tabs_while_minimized(b, url):
    """Chrome comes out of the taskbar for a new tab, unless it is asked for a background tab."""
    w = B.chrome_windows(b.pid)[0]
    B.user32.ShowWindow(w, B.MINIMIZED)
    seen, stop_, us = [], threading.Event(), B.user32.GetForegroundWindow()

    def spy():
        while not stop_.is_set():
            seen.append((bool(B.user32.IsIconic(w)), B.user32.GetForegroundWindow() != w))
            time.sleep(0.002)
    t = threading.Thread(target=spy)
    t.start()
    try:
        await open_(b, url + 'links.html')
        _, s = await click(b, 'link "new tab page"')
        assert s['url'].endswith('second.html') and len(b.order) == 2
        await b.tab(2, close=True)
        await open_(b, url + 'links.html')
        _, s = await click(b, 'link "second page"')                  # an ordinary link stays in its tab
        assert s['url'].endswith('second.html') and len(b.order) == 1
        await b.tab(1, close=True)                                   # the last tab is replaced by an empty one
        await b.look()
        bad = [i for i, x in enumerate(seen) if x != (True, True)]
        assert not bad, f'{len(bad)} of {len(seen)} looks, first {bad[:3]}, last {bad[-1]}: {seen[bad[0]]}'    # not for a moment
        for name, address in (('Popup', '?pop'), ('Other popup', '?pop2')):    # opened by a script: put away at once
            seen.clear()
            await open_(b, url + 'links.html')
            _, s = await click(b, f'button "{name}"')
            assert s['url'].endswith(address) and len(b.order) == 2
            print('out of the taskbar for', sum(not m for m, _ in seen), 'in front for', sum(not away for _, away in seen), 'of', len(seen), 'looks')
            assert seen[-1] == (True, True) and sum(not m for m, _ in seen) < 60 and B.user32.GetForegroundWindow() == us
            await b.tab(2, close=True)
        b.asked = time.time() + 5                                    # the user opens the window during an action: it stays open
        with b.reacting():
            B.user32.ShowWindow(w, B.RESTORED)
            await asyncio.sleep(0.3)
        assert not B.user32.IsIconic(w)
    finally:
        b.asked = 0
        stop_.set()
        t.join()
        back_behind(b, w)


async def test_never_came_to_the_front(b):
    assert [ms for ms in b.jumps if ms > 400] == []


@pytest.fixture
def quick(b):
    b.quick = True
    yield b
    b.quick = False


async def test_live_mode_every_key_arrives(quick, b, url):
    await b.open_url(url + 'slide.html')
    for keys in (['right'], ['down', 'left'], ['up']): assert (await b.press(keys))[1] == []
    assert await b.js('effective') == 4


async def test_live_mode_looks_when_the_page_has_reacted(quick, b, url):
    await b.open_url(url + 'restless.html')
    s = await b.look(); took = []
    for i in range(1, 7):                                            # things move all the time, also here every look shows the effect of the click
        t = time.time(); await b.click(ident(s, 'button "Dive"')); took.append(time.time() - t)
        s = await b.look(); assert f'{i} dives' in s['text']
    assert max(took) < 0.5, took
    await asyncio.sleep(1.2)                                         # the model's turn: the page sees what moves by itself
    t = time.time(); await b.click(ident(s, 'button "Later"'))       # shows its effect after 0.7 s: not waited for
    assert time.time() - t < 0.6 and 'late effect' not in (await b.look())['text']
    t = time.time(); await b.pause(3)                                # skipping a turn ends with the change, not after its 4 s
    assert time.time() - t < 1.5 and 'late effect' in (await b.look())['text']
    await b.js("m.textContent = 'later still'")                      # changed while the model was thinking
    await asyncio.sleep(0.3); t = time.time(); await b.pause(3)
    assert time.time() - t < 0.4


async def test_live_mode_tells_that_data_is_loading(quick, b, url):
    await b.open_url(url + 'restless.html')
    await b.js("void fetch('/slow')")
    await asyncio.sleep(0.1)
    assert 'Still loading' in (await b.look())['head']


async def test_a_control_that_became_another_is_not_clicked(b, url):
    await b.open_url(url + 'restless.html')
    s = await b.look(); i = ident(s, 'button "Dive"')
    await b.js("document.querySelector('button').textContent = 'Dive 12'"); await b.click(i)      # a counter is still the same button
    await b.js("document.querySelector('button').textContent = 'Delete all'")
    with pytest.raises(ToolError, match='has just become'): await b.click(i)
    assert '1 dives' in (await b.look())['text']
    await b.click(i)                                                 # now it was seen


async def test_numbers_do_not_carry_over_to_a_page_nobody_looked_at(b, url):
    await b.open_url(url + 'restless.html')
    i = ident(await b.look(), 'button "Dive"'); assert await b.same_page()
    await b.js(f"void setTimeout(() => location.href = {json.dumps(url + 'restless.html?2')}, 50)")
    await asyncio.sleep(1)
    assert not await b.same_page()
    for act in (b.click(i), b.type(i, 'x'), b.click_at(500, 500), b.choose(i, 'x')):
        with pytest.raises(ToolError, match='another page has come in'): await act
    s = await b.look(); assert await b.same_page() and '0 dives' in s['text']
    await b.click(ident(s, 'button "Dive"'))


# ── the user does what they like with the window ──
class Restless:
    """Brings the window to the front, sends it back, minimises, restores, moves and resizes it, all the time."""
    def __init__(self, b): self.b, self.on, self.did, self.stolen = b, True, [], []

    def state(self): return 'min' if B.user32.IsIconic(self.w) else 'front' if B.user32.GetForegroundWindow() == self.w else 'back'

    def run(self):
        u, self.w, i = B.user32, B.chrome_windows(self.b.pid)[0], 0
        self.me = u.GetForegroundWindow()
        def activate(h): u.keybd_event(0x87, 0, 2, 0); u.SetForegroundWindow(h)      # F24 released: lets this process change the front window
        while self.on:
            what = ('front', 'min', 'front', 'back', 'min', 'back', 'move', 'front', 'size', 'back')[i % 10]; i += 1
            if what == 'min': u.ShowWindow(self.w, B.MINIMIZE)
            else:
                if u.IsIconic(self.w): self.b.asked = time.time(); u.ShowWindow(self.w, B.RESTORED)     # as if clicked in the taskbar
                if what == 'front': activate(self.w)
                elif what == 'back': u.SetWindowPos(self.w, B.BOTTOM, 0, 0, 0, 0, 19); activate(self.me)
                elif what == 'move': u.SetWindowPos(self.w, 0, 80 + 40 * (i % 3), 60, 0, 0, 1 | 4 | 16)
                elif what == 'size': u.SetWindowPos(self.w, 0, 0, 0, 1100 + 60 * (i % 4), 850, 2 | 4 | 16)
            time.sleep(0.15); start = self.state(); self.did.append((what, start))
            for _ in range(8):                                       # until the next change the window has to stay as the user left it
                time.sleep(0.05)
                if self.on and self.state() != start: self.stolen.append((what, start, self.state())); break
        if u.IsIconic(self.w): u.ShowWindow(self.w, B.RESTORED)
        u.SetWindowPos(self.w, B.BOTTOM, 0, 0, 0, 0, 19); activate(self.me)


@pytest_asyncio.fixture(loop_scope='session')
async def restless(b):
    jumps, r = list(b.jumps), Restless(b)
    t = threading.Thread(target=r.run); t.start()
    yield r
    r.on = False; await asyncio.to_thread(t.join); b.jumps[:] = jumps


@pytest.mark.parametrize('live', [False, True])
async def test_restless_user_keys(b, url, restless, live):
    await b.open_url(url + 'slide.html')
    b.quick = live
    try:
        counted, truth = [], []
        for k in ['right', 'right', 'down', 'left', 'left', 'up', 'up', 'right', 'down', 'down']:
            n = await b.js('effective')
            _, dead = await b.press([k])
            counted.append(not dead); truth.append(await b.js('effective') > n)
        assert truth == [True, False, True, True, False, True, False, True, True, False]     # every key arrived
        assert live or counted == truth, f'counted {counted} truth {truth}'      # live mode does not check
        assert not restless.stolen, restless.stolen
    finally:
        b.quick = False


async def test_restless_user_form(b, url, restless):
    for i in range(3):
        s = await open_(b, url + 'form.html')
        await b.type(ident(s, 'input "Full name"'), f'Ann Lee {i}')
        await b.type(ident(await b.look(), 'textarea "Comment"'), 'two words')
        await b.click(ident(await b.look(), 'radio "Large"'))
        await b.choose(ident(await b.look(), 'select "Country"'), 'Singapore')
        await b.type(ident(await b.look(), 'input "Email"'), 'a@b.co', submit=True)
        text = (await b.look())['text']
        assert f'name=Ann+Lee+{i}' in text and 'comment=two+words' in text and 'size=l' in text and 'country=Singapore' in text, text
    assert not restless.stolen, restless.stolen


async def test_restless_user_drawing(b, url, restless):
    await b.open_url(url + 'draw.html')
    for i in range(8):
        s = await b.look(); assert s['b64']
        await b.drag([(100, 100), (250, 200), (400, 100)])
    strokes = await b.js('strokes')
    assert len(strokes) == 8 and all(len(s) > 10 for s in strokes) and not restless.stolen, (len(strokes), restless.stolen)
