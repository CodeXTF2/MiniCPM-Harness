"""The start options that the chat window and harness.cli share."""
import argparse, os
from pathlib import Path
from . import server
from .duplex import LiveEngine
from .engine import Engine
from .rules import FILE, Rules


def parser(prog, about):
    p = argparse.ArgumentParser(prog=prog, description=about)
    p.add_argument('--live', action='store_true', help='live mode: one screen and one action per beat')
    p.add_argument('--no-think', action='store_true', help='act without thinking first; /think on and /think off change it at any time')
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
        e = (LiveEngine if a.live else Engine)(a.api, a.api_key)
    except ValueError as x:
        p.error(str(x))
    e.thinking = not a.no_think
    return e


def rules(p, a):
    try:
        return Rules(a.prompt)
    except ValueError as x:
        p.error(str(x))
