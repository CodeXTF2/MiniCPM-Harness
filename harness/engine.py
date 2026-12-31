"""Turn mode: one request, one answer, over the chat API of the model server."""
import json, re, secrets
import httpx
from .compaction import Overflow
from .server import Server, EngineError

CONTEXT = 131072                                                     # tokens, when the server does not say how many it has


class Engine:
    thinking = True                                                  # False: it never thinks before it answers (--no-think, /think off)

    def __init__(self, url=None, key=None, args=(), env=None):
        self.server, self.context, self.last = Server('turn', url, key, args, env), CONTEXT, {}
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5), trust_env=False)

    async def ensure(self, status=lambda s: None):
        if not self.server.alive:
            await self.server.ensure(status)
            self.context = await self._context()

    async def _context(self):
        try:
            r = await self.http.get(self.server.url + '/props', headers=self.server.headers, timeout=10)
            if r.status_code == 401:
                raise EngineError('the model server wants a key: --api-key KEY or HARNESS_API_KEY')
            return int(r.json()['default_generation_settings']['n_ctx'])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return CONTEXT

    async def stop(self):
        await self.server.stop()

    async def chat(self, messages, tools=None, schema=None, think=400, max_tokens=2500, temperature=0.5, on_think=None, on_text=None):
        """One model turn. Returns {'think','text','calls':[{'id','name','args'}]}."""
        think = think if self.thinking else 0
        body = {'messages': messages, 'stream': True, 'max_tokens': max_tokens, 'temperature': temperature, 'top_p': 0.95,
                'stream_options': {'include_usage': True}, 'timings_per_token': False,
                'chat_template_kwargs': {'enable_thinking': think > 0}}
        if think > 0:
            body['thinking_budget_tokens'] = think
        if tools:
            body |= {'tools': tools, 'tool_choice': 'required', 'parallel_tool_calls': False}
        if schema:
            body['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'answer', 'schema': schema}}
        out = {'think': '', 'text': '', 'calls': [], 'finish': None}
        async with self.http.stream('POST', self.server.url + '/v1/chat/completions', json=body, headers=self.server.headers) as r:
            if r.status_code != 200:
                raise failure((await r.aread()).decode('utf-8', 'replace'))
            async for line in r.aiter_lines():
                if not line.startswith('data:') or line.strip() == 'data: [DONE]':
                    continue
                d = json.loads(line[5:])
                if 'error' in d:
                    raise failure(str(d['error']))
                if d.get('timings'):
                    self.last = d['timings']
                for c in d.get('choices') or []:
                    out['finish'] = c.get('finish_reason') or out['finish']
                    delta = c.get('delta') or {}
                    if t := delta.get('reasoning_content'):
                        out['think'] += t
                        on_think and on_think(t)
                    if t := delta.get('content'):
                        out['text'] += t
                        on_text and on_text(t)
                    for tc in delta.get('tool_calls') or []:
                        i = tc.get('index', 0)
                        while len(out['calls']) <= i:
                            out['calls'].append({'id': f'call_{secrets.token_hex(4)}', 'name': '', 'raw': ''})
                        f = tc.get('function') or {}
                        out['calls'][i]['name'] += f.get('name') or ''
                        out['calls'][i]['raw'] += f.get('arguments') or ''
        for c in out['calls']:
            try:
                c['args'] = json.loads(c['raw'] or '{}')
            except ValueError:
                c['args'] = None
        return out

    async def ask_json(self, prompt, schema, image=None, think=500, **kw):
        content = [{'type': 'text', 'text': prompt}]
        if image:
            content.insert(0, image_part(image))
        r = await self.chat([{'role': 'user', 'content': content}], schema=schema, think=think, temperature=0.3, **kw)
        m = re.search(r'\{.*\}', r['text'], re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except ValueError:
            return None

    @property
    def used(self):
        """Tokens in the context after the last turn."""
        t = self.last
        return t.get('prompt_n', 0) + t.get('cache_n', 0) + t.get('predicted_n', 0)


def failure(text):
    return Overflow(text[:500]) if re.search(r'exceed_context_size|context size has been exceeded|exceeds the available context', text, re.I) else EngineError(text[:500])


def image_part(b64):
    return {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + b64}}
