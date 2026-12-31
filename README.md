# MiniCPM-o 5.5 agent for Windows

A text chat in the terminal that controls windows behind yours. It plans and works through long tasks: websites in its own Chrome window,
Windows apps in the background. The model runs in a separate server, on this PC or somewhere else.

## Set up
Windows 10 or 11, Python 3.12, Chrome, and Visual Studio 2022 with C++ and C#.

1. This repository:
   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   .\helper\build.ps1
   ```
2. The model server: [our fork of llama.cpp-omni](https://github.com/CodeXTF2/llama.cpp-omni). How to build it and which weights it needs is in
   its [docs/agent-server.md](https://github.com/CodeXTF2/llama.cpp-omni/blob/master/docs/agent-server.md). Put it beside this folder as
   `..\llama.cpp-omni`, or tell the agent where it is (see below).
3. The weights: in `models`, or in any other folder.

## Start

    .\agent.ps1                                        starts the server too (about 15 s to load the model)
    .\agent.ps1 --live                                 live mode: one picture and one action per beat, faster, thinks less
    .\agent.ps1 --no-think                             acts without thinking first, also with --live; `/think on` and `/think off` change it at any time
    .venv\Scripts\python.exe -m harness.cli "request"  one request without the chat window

Type a request. You see its thoughts, every action and its result, and the plan. Type at any time to correct it.
**Esc** or `stop` ends the task at once; `continue` picks it up again. `/help` lists the rest.

## The model server
| Option | Variable | |
|---|---|---|
| `--api URL` | `HARNESS_API` | use the server at this address. The agent then starts and stops nothing |
| `--api-key KEY` | `HARNESS_API_KEY` | its key. The variable is better: other programs can read the options of a running program |
| `--engine DIR` | `HARNESS_ENGINE` | without `--api`: folder of the fork, default `..\llama.cpp-omni` |
| `--models DIR` | `HARNESS_MODELS` | without `--api`: folder with the weights, default `models` |

To run the server yourself, for example on another PC (it asks for a key there):

    $env:LLAMA_API_KEY = 'choose a long key'
    python tools\server\agent-serve.py live --models D:\models --port 8080 --host 0.0.0.0      # in the folder of the fork
    $env:HARNESS_API_KEY = 'the same key'
    .\agent.ps1 --live --api http://that-pc:8080                                               # here

- `turn` belongs to the normal mode (`POST /v1/chat/completions`), `live` to `--live` (WebSocket `/backend`). The agent says so if they do not match.
- **Pictures and texts of everything the agent looks at go to that address.** Use `https` or a network you trust.
- Only the two servers of the fork are tested. Other servers with a chat API may lack what the agent sends along (tool choice, thinking budget).

## How it keeps going
- The program runs the loop, not the model: look at the screen, choose one action, do it, see what changed, repeat.
- The model has to choose an action every turn. It sees the goal next to the current screen and decides itself when the task is
  finished; nothing overrules it. A task without an end ("until I say stop") runs until you stop it or give it an end.
- Actions that did nothing twice on the same screen are blocked. When it goes round in circles it has to make a new plan, and after
  three of those it asks you.
- Plan and notes are kept apart from the chat history. Old history is summarised when it gets long.
- Everything is saved after each action in `harness-data\sessions`. `/resume` goes on after a restart.

## Where it works
- **Websites:** its own Chrome window with its own profile (`harness-data\chrome-profile`). Sign in there once where needed; it does not
  see your normal browser. `/show` brings the window to the front, and you can leave it on a second screen.
- **Windows apps:** behind your windows, with its own purple cursor. Some apps ignore this; then it asks to use your real mouse.
- **Files:** only `harness-data\workspace`, no programs or scripts.
- **Its windows are yours to handle:** open, minimise, move or cover them at any time while it works. A window you open stays open, one you
  leave stays behind, and your focus stays where you are. It opens a minimised app window again, behind yours, because Windows apps show no
  controls while minimised. Its browser can stay minimised.
- **Drawing (for example in Paint)** only works where the app is visible. It asks once, then lifts the window for the moment of each stroke.

## Limits
- It asks before it pays, deletes, sends or opens a messaging or mail app if your request did not mention that. This is a check of names on
  buttons and words in your request, not a guarantee. Stay near for anything important.
- It does not type passwords, solve CAPTCHAs or use command windows.
- A Windows app may take the focus for up to about 0.1 s when it starts or gets text. Keys you press in that moment are sent on to your window.
- When a website opens a pop-up tab by script while its browser is minimised, the window shows for about 0.02 s.
- Shortcut keys do not reach every Windows app in the background.

## Speed
Depends on the server; the numbers are in the fork's [docs/agent-server.md](https://github.com/CodeXTF2/llama.cpp-omni/blob/master/docs/agent-server.md). To measure with the agent's own requests:

    .venv\Scripts\python.exe -m harness.bench.speed record                       once: runs the agent on local pages and keeps its requests
    $env:BENCH_N=24; .venv\Scripts\python.exe -m harness.bench.speed NAME [ENV=VALUE] [--server-option]

## Folders
- `harness`: the agent. `server.py` finds or starts the model server, `engine.py` is turn mode, `duplex.py` live mode, `agent.py` the loop.
- `helper`: controls Windows apps (`build.ps1`). Partly from CPM-o Desktop, Apache 2.0, see `helper\NOTICE`.
- `harness-data`: sessions, the agent's browser profile and logs. Private, not part of the repository.
- Tests: `.venv\Scripts\python.exe -m pytest harness/tests` (test_browser opens a Chrome window of its own).

## License
[Apache 2.0](LICENSE). `helper/CuaHelper.cs` is a port of a part of CPM-o Desktop, see [helper/NOTICE](helper/NOTICE).
