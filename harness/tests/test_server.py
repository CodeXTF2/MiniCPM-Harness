"""Where the model server is and who starts it, with small pretend servers: no model, no graphics card."""
import asyncio, http.server, json, threading, time
import pytest, websockets
from harness import server as S
from harness.duplex import Live, LiveEngine
from harness.engine import Engine
from harness.options import engine as make, parser

pytestmark = pytest.mark.asyncio


class Api(http.server.BaseHTTPRequestHandler):
    """The chat API as far as the agent uses it. Loading for the first `slow` questions."""
    def log_message(self, *a): pass
    def answer(self, code, body, **headers):
        self.send_response(code); [self.send_header(k.replace('_', '-'), v) for k, v in headers.items()]
        self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        s = self.server
        if self.path == '/health':
            s.slow -= 1
            return self.answer(503 if s.slow >= 0 else 200, b'{}', **s.extra)
        if s.key and self.headers.get('Authorization') != f'Bearer {s.key}': return self.answer(401, b'{}')
        self.answer(200, json.dumps({'default_generation_settings': {'n_ctx': 12345}}).encode())
    def do_POST(self):
        s = self.server; s.asked.append((self.path, self.headers.get('Authorization'), json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
        self.answer(200, b'data: {"choices":[{"delta":{"content":"{\\"a\\": 1}"}}]}\n\ndata: [DONE]\n\n')


@pytest.fixture
def api():
    s = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Api)
    s.slow, s.key, s.extra, s.asked, s.url = 0, None, {}, [], f'http://127.0.0.1:{s.server_port}'
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


@pytest.mark.parametrize('typed,used', [('pc:8080', 'http://pc:8080'), ('http://pc:8080/v1/', 'http://pc:8080'), (' https://a.b/llm ', 'https://a.b/llm')])
async def test_address(typed, used):
    assert S.address(typed) == used


async def test_a_given_server_is_used_and_never_stopped(api):
    api.key, api.slow = 'secret', 2
    e, seen = Engine(api.url + '/v1', 'secret'), []
    await e.ensure(seen.append)
    assert e.context == 12345 and any('waiting' in s for s in seen) and e.server.proc is None
    assert await e.ask_json('q', {}) == {'a': 1}
    assert api.asked[0][:2] == ('/v1/chat/completions', 'Bearer secret')
    await e.stop(); await e.ensure()
    assert await e.ask_json('q', {}) == {'a': 1}


async def test_clear_words_when_it_cannot_be_used(api, monkeypatch):
    api.key = 'secret'
    with pytest.raises(S.EngineError, match='wants a key'): await Engine(api.url).ensure()
    api.extra = {'X_Engine': 'comni'}
    with pytest.raises(S.EngineError, match='without --turn'): await Engine(api.url, 'secret').ensure()
    api.extra = {}
    with pytest.raises(S.EngineError, match='with --turn'): await LiveEngine(api.url, 'secret').ensure()
    monkeypatch.setattr(S.Server, 'CONNECT', 0.5)
    with pytest.raises(S.EngineError, match='no model server answers'): await Engine(f'http://127.0.0.1:{S.free_port()}').ensure()
    monkeypatch.setattr(S, 'ENGINE', S.ROOT / 'nowhere')
    with pytest.raises(S.EngineError, match='--api'): await Engine().ensure()


async def test_live_server_gets_the_key(api):
    """/health and /backend are on one port in the real server; here the WebSocket has its own."""
    heard = []
    async def backend(ws):
        heard.append((ws.request.path, ws.request.headers.get('Authorization')))
        async for m in ws:
            heard.append(json.loads(m)['type']); await ws.send('{"type": "session.created"}')
    async def check(ws, request):
        if request.headers.get('Authorization') != 'Bearer k': return ws.respond(401, 'no')
    api.extra = {'X_Engine': 'comni'}
    async with websockets.serve(backend, '127.0.0.1', 0, process_request=check) as w:
        port = w.sockets[0].getsockname()[1]
        for key in ('k', None):
            e = LiveEngine(api.url, key)
            await e.server.ensure(); e.server.url = f'http://127.0.0.1:{port}'
            if key:
                await e._warm(lambda s: None)
                assert heard == [('/backend', 'Bearer k'), 'session.init'] and e.server.alive
            else:
                with pytest.raises(S.EngineError, match='wants a key'): await e._warm(lambda s: None)
                assert not e.server.alive


async def test_own_server_is_started_with_a_key_and_ends_with_everything_it_started(tmp_path, monkeypatch):
    script = tmp_path / 'tools/server/agent-serve.py'
    script.parent.mkdir(parents=True)
    script.write_text('''import http.server, os, subprocess, sys
if sys.argv[1] == 'child':
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self): self.send_response(200); b = (' '.join(sys.argv[3:]) + ' ' + os.environ['LLAMA_API_KEY']).encode(); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    http.server.HTTPServer(('127.0.0.1', int(sys.argv[2])), H).serve_forever()
if '--fail' in sys.argv: print('no room on the card'); sys.exit(3)
subprocess.Popen([sys.executable, __file__, 'child', sys.argv[sys.argv.index('--port') + 1], *sys.argv[1:]], stdout=sys.stdout, stderr=sys.stderr).wait()
''')
    monkeypatch.setattr(S, 'ENGINE', tmp_path); monkeypatch.setattr(S, 'DATA', tmp_path)
    s = S.Server('turn', args=['--no-draft']); s.log = tmp_path / 'x.log'
    await s.ensure()
    import httpx
    async with httpx.AsyncClient(trust_env=False) as h:
        text = (await h.get(s.url)).text
        assert text.startswith('turn --models') and '--no-draft' in text and text.endswith(s.key)
        await s.stop()
        assert not s.alive
        with pytest.raises(httpx.HTTPError): await h.get(s.url, timeout=1)
    s = S.Server('turn', args=['--fail']); s.log = tmp_path / 'x.log'
    with pytest.raises(S.EngineError, match='no room on the card'): await s.ensure()


async def test_options(monkeypatch):
    def of(*argv): p = parser('x', ''); return make(p, p.parse_args(argv))
    e = of('--api', 'pc:1', '--api-key', 'k', '--no-think')
    assert isinstance(e, LiveEngine) and e.server.remote and (e.server.url, e.server.key, e.thinking) == ('http://pc:1', 'k', False)
    e = of('--turn')
    assert isinstance(e, Engine) and not e.server.remote and e.thinking
    with pytest.raises(SystemExit): of('--api', 'ftp://x')
    e = of(); assert (e.delay, e.burst, e.burst_delay) == (None, 1, 0.2)
    e = of('--delay', '0', '--burst', '3', '--burst-delay', '0.5'); assert (e.delay, e.burst, e.burst_delay) == (0, 3, 0.5)
    for bad in (('--delay', '-1'), ('--delay', 'nan'), ('--burst', '0'), ('--burst', 'x'), ('--burst-delay', 'auto')):
        with pytest.raises(SystemExit): of(*bad)
    monkeypatch.setenv('HARNESS_API', 'http://env:2'); monkeypatch.setenv('HARNESS_API_KEY', 'z')
    e = of(); assert (e.server.url, e.server.key) == ('http://env:2', 'z')


async def test_waits_until_the_last_session_is_freed():
    tries = []
    async def backend(ws):
        await ws.recv(); tries.append(1)
        await ws.send('{"type": "session.created"}' if len(tries) == 3 else '{"type": "session.closed", "reason": "session_limit_reached"}')
        await ws.wait_closed()
    async with websockets.serve(backend, '127.0.0.1', 0) as srv:
        s = Live(S.Server('live', f'http://127.0.0.1:{srv.sockets[0].getsockname()[1]}'))
        await s.open('x', []); await s.close()
        assert len(tries) == 3
        s.FREE = 0; tries[:] = [1] * 5
        with pytest.raises(S.EngineError, match='session_limit'): await s.open('x', [])
