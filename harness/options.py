"""The start options that the chat window and harness.cli share."""
import argparse, math, os
from pathlib import Path
from . import server
from .duplex import LiveEngine
from .engine import Engine
from .rules import FILE, Rules


def delay(text):
    """Seconds from 0 upwards, or None for auto."""
    if text.strip().lower() == 'auto':
        return None
    try:
        s = float(text)
    except ValueError:
        s = -1
    if not 0 <= s < math.inf:
        raise ValueError(f'"{text}" is not a delay. Use seconds from 0 upwards, such as 0.5, or auto')
    return s


def burst(text, gap):
    """The most actions from one look at the screen, and the seconds between them."""
    if not text.strip().isdecimal() or int(text) < 1:
        raise ValueError(f'"{text}" is not a number of actions. Use 1 or more; 1 means no bursts')
    s = delay(gap)
    if s is None:
        raise ValueError('the delay in a burst needs a number of seconds, such as 0.2')
    return int(text), s


def frames(text):
    s = text.strip().lower()
    if s not in ('hd', 'compressed'):
        raise ValueError(f'"{text}" is not a kind of frames. Use hd or compressed')
    return s


def windows(text):
    """Does it work in front? 'foreground' or 'background', or the start of it."""
    s = text.strip().lower()
    kind = next((k for k, short in (('foreground', 'fg'), ('background', 'bg')) if s == short or len(s) > 3 and k.startswith(s)), None)
    if not kind:
        raise ValueError(f'"{text}" is not a place for the windows. Use foreground or background')
    return kind == 'foreground'


def parser(prog, about):
    p = argparse.ArgumentParser(prog=prog, description=about)
    m = p.add_mutually_exclusive_group()
    m.add_argument('--turn', action='store_true', help='turn mode: separate requests instead of one live session. Slower, thinks more')
    m.add_argument('--live', action='store_true', help=argparse.SUPPRESS)        # the default now; older commands still name it
    p.add_argument('--no-think', action='store_true', help='act without thinking first; /think on and /think off change it at any time')
    p.add_argument('--delay', metavar='SECONDS', default=os.environ.get('HARNESS_DELAY', 'auto'), help='live mode: the wait between an action and the next look, from 0 upwards. auto: until the page reacts, at most 0.2; /delay changes it at any time (HARNESS_DELAY)')
    p.add_argument('--burst', metavar='N', default=os.environ.get('HARNESS_BURST', '1'), help='live mode: let the model do up to N actions from one look at the screen; it can always do fewer. 1: no bursts (HARNESS_BURST)')
    p.add_argument('--burst-delay', metavar='SECONDS', default=os.environ.get('HARNESS_BURST_DELAY', '0.2'), help='the wait between the actions of a burst, from 0 upwards (HARNESS_BURST_DELAY, normally 0.2)')
    p.add_argument('--frames', metavar='KIND', default=os.environ.get('HARNESS_FRAMES', 'compressed'), help='live mode: compressed (fast) or hd (about 4 times the pixels, slower, fills the context sooner); /frames changes it at any time (HARNESS_FRAMES)')
    p.add_argument('--windows', metavar='WHERE', default=os.environ.get('HARNESS_WINDOWS', 'background'), help='background: works behind your windows. foreground: works in front, in apps with your mouse and keyboard; /windows changes it at any time (HARNESS_WINDOWS)')
    p.add_argument('--prompt', metavar='FILE', type=Path, help=f'system prompt and rules (HARNESS_PROMPT, now {FILE})')
    g = p.add_argument_group('model server')
    g.add_argument('--api', metavar='URL', default=os.environ.get('HARNESS_API'), help='address of a running server, such as http://127.0.0.1:8080. Nothing is started then (HARNESS_API)')
    g.add_argument('--api-key', metavar='KEY', default=os.environ.get('HARNESS_API_KEY'), help='its key. Other programs can see it here, so better set HARNESS_API_KEY')
    g.add_argument('--engine', metavar='DIR', type=Path, help=f'without --api: folder of the llama.cpp-omni fork, which is then started (HARNESS_ENGINE, now {server.ENGINE})')
    g.add_argument('--models', metavar='DIR', type=Path, help=f'without --api: folder with the weights (HARNESS_MODELS, now {server.MODELS})')
    return p


def engine(p, a):
    server.ENGINE, server.MODELS = (a.engine or server.ENGINE).resolve(), (a.models or server.MODELS).resolve()
    try:
        wait, (most, gap) = delay(a.delay), burst(a.burst, a.burst_delay)
        kind = frames(a.frames)
        e = (Engine if a.turn else LiveEngine)(a.api, a.api_key)
    except ValueError as x:
        p.error(str(x))
    e.thinking, e.delay = not a.no_think, wait
    e.burst, e.burst_delay, e.frames = most, gap, kind
    return e


def front(p, a):
    try:
        return windows(a.windows)
    except ValueError as x:
        p.error(str(x))


def rules(p, a):
    try:
        return Rules(a.prompt)
    except ValueError as x:
        p.error(str(x))
