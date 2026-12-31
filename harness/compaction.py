"""Auto-compaction, ported from oh-my-pi (https://github.com/can1357/oh-my-pi, commit c1c5cea, packages/agent/src/compaction). MIT, see omp/LICENSE.
The prompts in omp/ are unchanged. Left out: what needs files, other providers or a session tree.

An entry is an item of Agent.history: a message from the user, or a tool call together with its result. So every entry is a valid cut point."""
import json, math, re
from pathlib import Path

RESERVE_TOKENS = 16384                                               # kept free for the next prompt and answer; at least 15 % of the context
KEEP_RECENT_TOKENS = 20000
RECOVERY_BAND = 0.8                                                  # after a compaction the context must be below this share of the threshold
MAX_SUMMARY_TOKENS = RESERVE_TOKENS
MIN_SUMMARY_INPUT_TOKENS = 16384
TOOL_RESULT_MAX_CHARS = 2000
FILES = Path(__file__).parent / 'omp'
SUMMARY, UPDATE, TURN_PREFIX, SYSTEM, CONTEXT = ((FILES / f'{n}.md').read_text(encoding='utf-8').strip() for n in ('compaction-summary', 'compaction-update-summary', 'compaction-turn-prefix', 'summarization-system', 'compaction-summary-context'))
TAGS = re.compile(r'<\s*/?\s*(?:conversation|previous-summary)\s*>', re.I)


class Overflow(Exception):
    """The server says that the prompt is too long."""


# ── when ──
def reserve(window):
    share = max(1, math.floor(window * 0.15))
    r = max(share, RESERVE_TOKENS)
    return share if r >= window - share else r


def threshold(window):
    return max(0, min(window - 1, window - reserve(window)))


def should_compact(used, window):
    return window > 0 and used > threshold(window)


# ── what ──
def count(text):
    return math.ceil(len(text) / 4)


def serialize(entries):
    parts = []
    for h in entries:
        if 'user' in h:
            parts.append(f'[User]: {h["user"]}')
            continue
        parts.append(f'[Tool Call]: {h["name"]}({", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in h["args"].items())})')
        if r := h.get('result'):
            parts.append(f'[Tool Result]: {r}' if len(r) <= TOOL_RESULT_MAX_CHARS else f'[Tool Result]: {r[:TOOL_RESULT_MAX_CHARS]}\n\n[... {len(r) - TOOL_RESULT_MAX_CHARS} more characters truncated]')
    return escape('\n\n'.join(parts))


def escape(text):
    """Text from pages must not close or imitate our own tags."""
    return TAGS.sub(lambda m: '&lt;' + m[0][1:], text)


def tokens(h):
    return count(h['user']) if 'user' in h else count(h['name'] + json.dumps(h['args'], ensure_ascii=False)) + count(h.get('result') or '')


def cut_point(entries, keep):
    """The oldest recent entries that fit into keep tokens. The newest one stays even when it alone is larger."""
    total, cut = 0, len(entries) - 1
    for i in range(len(entries) - 1, -1, -1):
        total += tokens(entries[i])
        if total > keep:
            break
        cut = i
    turn = -1 if 'user' in entries[cut] else next((i for i in range(cut, -1, -1) if 'user' in entries[i]), -1)
    return cut, turn


def prepare(entries, used, window):
    """(to summarise, start of a turn that is cut in two, recent entries), or None when there is nothing to summarise."""
    if not entries:
        return None
    band = math.floor(threshold(window) * RECOVERY_BAND)
    floor = min(reserve(window), RESERVE_TOKENS)
    keep = min(KEEP_RECENT_TOKENS, max(1, band - floor if band > floor else band // 2))
    estimated = sum(map(tokens, entries))
    if estimated and used / estimated > 1:                           # our count is too low, or the rest of the prompt is large
        keep = max(1, math.floor(keep / (used / estimated)))
    cut, turn = cut_point(entries, keep)
    if cut == 0:
        return None
    end = turn if turn >= 0 else cut
    return entries[:end], entries[end:cut], entries[cut:]


# ── how ──
async def generate(complete, entries, window, previous='', focus='', context=()):
    """Summarises in as many parts as needed; each part updates the summary of the ones before."""
    limit = min(math.floor(0.8 * RESERVE_TOKENS), MAX_SUMMARY_TOKENS)
    budget = max(1, math.floor(window * 0.8) - limit)
    least = min(MIN_SUMMARY_INPUT_TOKENS, max(1024, window // 8))
    start = 0
    while True:
        carried = escape(previous)
        room = max(1, budget - count(carried))
        end, total = start, 0
        while end < len(entries):
            n = count(serialize([entries[end]])) + 1
            if end > start and total + n > room:
                break
            total, end = total + n, end + 1
        text = serialize(entries[start:end])
        if count(text) > room:                                       # a single entry that is too large
            keep = max(1024, math.floor(len(text) * room * 0.95 / count(text)))
            text = f'{text[:keep]}\n\n[... {len(text) - keep} more characters truncated]' if keep < len(text) else text
        prompt = f'<conversation>\n{text}\n</conversation>\n\n' + (f'<previous-summary>\n{carried}\n</previous-summary>\n\n' if carried else '')
        prompt += additional(context) + (UPDATE if carried else SUMMARY) + (f'\n\nAdditional focus: {focus}' if focus else '')
        try:
            previous = await complete(SYSTEM, prompt, limit)
        except Overflow:
            sent = min(room, count(text))
            if sent <= least:
                raise
            budget = count(carried) + max(least, sent // 2)
            continue
        if not previous.strip():
            raise ValueError('the summary is empty')
        start = end
        if start >= len(entries):
            return previous.strip()


async def turn_prefix(complete, entries, context=()):
    limit = min(math.floor(0.5 * RESERVE_TOKENS), MAX_SUMMARY_TOKENS)
    s = await complete(SYSTEM, f'<conversation>\n{serialize(entries)}\n</conversation>\n\n{additional(context)}{TURN_PREFIX}', limit)
    if not s.strip():
        raise ValueError('the summary is empty')
    return s.strip()


def additional(lines):
    return '<additional-context>\n' + '\n'.join(f'- {l}' for l in lines) + '\n</additional-context>\n\n' if lines else ''


async def compact(complete, prepared, window, previous='', focus='', context=()):
    """The new summary. complete(system, prompt, max_tokens) asks the model."""
    old, prefix, _ = prepared
    history = await generate(complete, old, window, previous, focus, context) if old or previous else 'No prior history.'
    if not prefix:
        return history
    return f'{history}\n\n---\n\n**Turn Context (split turn):**\n\n{await turn_prefix(complete, prefix, context)}'


def render(summary):
    return CONTEXT.replace('{{summary}}', summary)
