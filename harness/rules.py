"""prompt.md: the system prompt, and above it what the agent asks about first and what it never does. The code enforces both lists."""
import os
from pathlib import Path
from .server import ROOT

FILE = Path(os.environ.get('HARNESS_PROMPT') or ROOT / 'prompt.md')
ASK = ('paying', 'deleting', 'sending', 'private apps', 'raising windows', 'real mouse')
NEVER = {                                                            # what the model is told about each
    'passwords': 'Never type a password. For a sign-in use ask_user.',
    'captchas': 'Never solve a CAPTCHA. Use another site, or ask_user to solve it.',
    'command windows': 'Never use command windows or the registry editor.',
    'other folders': 'Read and write files only in the work folder.',
    'programs': 'Never write programs or scripts to a file.',
}


class Rules:
    def __init__(self, file=None):
        self.file = Path(file or FILE).resolve()
        try:
            text = self.file.read_text(encoding='utf-8-sig').replace('\r\n', '\n')
        except (OSError, UnicodeDecodeError) as e:
            raise ValueError(f'cannot read the prompt file {self.file}: {e}')
        head, line, body = text.partition('\n---\n')
        if not line or not body.strip():
            raise ValueError(f'{self.file}: a line with --- must stand between the two lists and the prompt')
        found = {}
        for l in head.splitlines():
            if l.strip() and not l.startswith('#'):
                name, _, words = l.partition(':')
                found[name.strip().lower()] = [w for w in (x.strip().lower() for x in words.split(',')) if w and w != 'none']
        for name, known in (('ask before', ASK), ('never', NEVER)):
            if name not in found:
                raise ValueError(f'{self.file}: the line "{name}:" is missing. For an empty list write "{name}: none"')
            if bad := [w for w in found[name] if w not in known]:
                raise ValueError(f'{self.file}: "{name}" does not know {", ".join(bad)}. Possible: {", ".join(known)}')
        if more := set(found) - {'ask before', 'never'}:
            raise ValueError(f'{self.file}: unknown line "{more.pop()}"')
        self.ask, self.never = frozenset(found['ask before']), frozenset(found['never'])
        self.prompt = body.strip() + ''.join('\n- ' + s for name, s in NEVER.items() if name in self.never)
