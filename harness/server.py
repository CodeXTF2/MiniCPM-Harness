"""The model server: one somewhere else, given by its address, or one started here from the engine's own folder."""
import asyncio, ctypes, os, secrets, socket, subprocess, sys, time
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit
import httpx

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'harness-data'
ENGINE = Path(os.environ.get('HARNESS_ENGINE') or ROOT.parent / 'llama.cpp-omni')      # https://github.com/CodeXTF2/llama.cpp-omni
MODELS = Path(os.environ.get('HARNESS_MODELS') or ROOT / 'models')


class EngineError(Exception):
    pass


class Job:
    """Windows ends every process in the job, and what these started, when this program ends, even if its window is just closed."""
    def __init__(self):
        k = self.k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = k.CreateJobObjectW(None, None)
        info = (ctypes.c_ubyte * 144)()                               # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, 64-bit
        ctypes.c_uint32.from_buffer(info, 16).value = 0x2000          # LimitFlags = KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(self.handle, 9, ctypes.byref(info), 144):
            raise OSError(ctypes.get_last_error(), 'job object')

    def add(self, process):
        self.k.AssignProcessToJobObject(self.handle, int(process._handle))

    def processes(self):
        """Handles of everything that runs in the job now."""
        ids = (ctypes.c_size_t * 65)()                                # JOBOBJECT_BASIC_PROCESS_ID_LIST: two 32-bit counts, then the ids
        self.k.QueryInformationJobObject(self.handle, 3, ctypes.byref(ids), ctypes.sizeof(ids), None)
        n = min(64, ctypes.c_uint32.from_buffer(ids, 4).value)
        return [h for h in (self.k.OpenProcess(0x100000, False, i) for i in ids[1:n + 1]) if h]      # SYNCHRONIZE

    def end(self, limit=15):
        """Ends all of it and waits until it is really gone: Windows takes about 2 s to clear a loaded model off the card."""
        handles, t0 = self.processes(), time.time()
        self.k.TerminateJobObject(self.handle, 1)
        for h in handles:
            self.k.WaitForSingleObject(h, max(0, int(1000 * (limit - (time.time() - t0)))))
        for h in (*handles, self.handle):
            self.k.CloseHandle(h)


_job = None


def spawn(args, job=None, **kw):
    global _job
    if not job:
        job = _job = _job or Job()
    p = subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW, **kw)
    job.add(p)
    return p


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def address(url):
    """What the user typed as a plain base address: "pc:8080", "http://pc:8080/v1/" -> "http://pc:8080"."""
    url = url.strip().rstrip('/')
    url = url if '://' in url else 'http://' + url
    p = urlsplit(url)
    if p.scheme not in ('http', 'https') or not p.hostname:
        raise ValueError(f'not an address of a model server: {url}')
    return url.removesuffix('/v1')


class Server:
    """mode is 'turn' (POST /v1/chat/completions) or 'live' (WebSocket /backend). With a url nothing is ever started or stopped here."""
    LOAD, CONNECT = 240, 5                                           # seconds: to load the model, and to get a first answer from a given address

    def __init__(self, mode, url=None, key=None, args=(), env=None):
        self.mode, self.remote, self.args, self.env = mode, bool(url), list(args), env or {}
        self.url = address(url) if url else None
        self.key = key if url else secrets.token_hex(16)             # web pages can reach local ports, so our own server asks for a key
        self.proc = self.job = None
        self.ready, self.starting, self.info = False, asyncio.Lock(), {}   # info: what /health says
        self.log = DATA / ('engine.log' if mode == 'turn' else 'live-engine.log')

    @property
    def headers(self):
        return {'Authorization': f'Bearer {self.key}'} if self.key else {}

    @property
    def alive(self):
        return self.ready and (self.remote or self.proc is not None and self.proc.poll() is None)

    async def ensure(self, status=lambda s: None):
        async with self.starting:                                    # a second caller waits for the load that is already running
            if not self.alive:
                await self.start(status)

    async def start(self, status=lambda s: None):
        await self.stop()
        if not self.remote:
            self._launch()
        proc, t0, seen = self.proc, time.time(), False
        async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(5, connect=2)) as http:
            while time.time() - t0 < self.LOAD:
                if proc and proc.poll() is not None:
                    if self.proc is not proc:
                        raise EngineError('loading was stopped')
                    raise EngineError(f'the model server stopped while loading: {self._last_line()} (all of it: {self.log})')
                try:
                    r = await http.get(self.url + '/health')
                    seen = True
                    if r.status_code == 200:
                        self._same_kind(r)
                        self.info = self._json(r)
                        self.ready = True
                        return
                    if r.status_code != 503:                         # 503: still loading
                        raise EngineError(f'{self.url} is not a model server this agent can use (/health answered {r.status_code})')
                except httpx.HTTPError as e:
                    if self.remote and not seen and time.time() - t0 > self.CONNECT:
                        raise EngineError(f'no model server answers at {self.url} ({type(e).__name__})')
                status(('waiting for the model server' if self.remote else 'loading the model') + f' {time.time() - t0:.0f}s')
                await asyncio.sleep(0.5)
        raise EngineError(f'the model did not load in {self.LOAD // 60} minutes')

    @staticmethod
    def _json(r):
        try:
            return dict(r.json())
        except (ValueError, TypeError):
            return {}

    def _same_kind(self, r):
        live = r.headers.get('X-Engine') == 'comni'
        if live and self.mode == 'turn':
            raise EngineError(f'{self.url} is a live server: start the agent with --live')
        if not live and self.mode == 'live':
            raise EngineError(f'{self.url} is not a live server: start the agent without --live')

    def _launch(self):
        script = ENGINE / 'tools/server/agent-serve.py'
        if not script.exists():
            raise EngineError(f'the engine is not in {ENGINE}. Give its folder with --engine, or the address of a running server with --api')
        DATA.mkdir(exist_ok=True)
        port = free_port()
        self.url, self.job = f'http://127.0.0.1:{port}', Job()
        with open(self.log, 'wb') as log:
            self.proc = spawn([sys.executable, '-u', str(script), self.mode, '--models', str(MODELS), '--port', str(port), *self.args], self.job,
                              stdin=subprocess.DEVNULL, stdout=log, stderr=log, env={**os.environ, 'LLAMA_API_KEY': self.key, **self.env})

    def _last_line(self):
        text = self.log.read_text(encoding='utf-8', errors='replace').strip()
        return text.splitlines()[-1][:300] if text else 'it wrote nothing'

    async def stop(self):
        """Ends our own server. One that was only given by its address stays up."""
        self.ready = False
        proc, job, self.proc, self.job = self.proc, self.job, None, None
        if job:
            await asyncio.shield(asyncio.to_thread(job.end))         # the start script and the server it started
            proc.wait()
