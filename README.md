# MiniCPM-Harness

A minimal PoC terminal agent for Windows that drives a browser and desktop apps in the background, using MiniCPM-o 5.5 running locally.

Idk if this is good as a daily driver but i built it to improve the long(er) horizon task following capabilities compared to the default harness that came with MiniCPM-o 5.5, as the default harness was terminating prematurely rather than solving multi step tasks to achieve its goal (I tested it on 2048 lol) 

## Setup

Requires Windows, Python 3.12, Chrome and Visual Studio 2022 (C++ and C#).

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.\helper\build.ps1
```

Then build the model server, using the official llama.cpp-omni or [my optimized fork](https://github.com/CodeXTF2/llama.cpp-omni), and download the weights: see its [docs/agent-server.md](https://github.com/CodeXTF2/llama.cpp-omni/blob/master/docs/agent-server.md). By default the harness looks for the fork in `..\llama.cpp-omni` and the weights in `models`.

## Usage

```powershell
.\agent.ps1              # live mode: full duplex, faster, less thinking
.\agent.ps1 --turn       # turn mode: slower, thinks more
.\agent.ps1 --no-think   # skip thinking, works in both modes
.\agent.ps1 --delay 0.5  # fixed wait after every action, from 0 seconds upwards
.\agent.ps1 --burst 3    # up to 3 actions from one look, 0.2 s apart (--burst-delay)
.\agent.ps1 --frames hd  # detailed pictures, slower
.\agent.ps1 --windows foreground   # work in front instead of behind your windows
.venv\Scripts\python.exe -m harness.cli "request"   # single request, no TUI
```

Without `--delay` (or `HARNESS_DELAY`), live mode looks again as soon as the page reacts, after 0.2 s at the latest. `/delay 0.5` and `/delay auto` change it while it runs. A newly opened page always gets up to 0.8 s to load.

With `--burst N` (or `HARNESS_BURST`) the model may send up to N actions at once; it decides how many. A burst ends early when an action fails or another page or window opens. `/burst 3 0.2` changes it while it runs, `/burst 1` turns it off. It is off by default: on pages that change with every click, the model tends to guess ahead.

Live mode sends `compressed` pictures by default, about 530 x 370 pixels. `--frames hd` (or `HARNESS_FRAMES`, or `/frames hd` while it runs) sends about 4 times the pixels, for games, drawings and apps where the text of the page is not enough. The text of a page is sent as text either way. A model server on another machine must be up to date and started with `agent-serve.py`; others ignore it, and may miss what you say during a task.

Type a request, or a correction while it works. Esc stops, `continue` resumes, `/help` lists the commands. It can also look into and work in windows you already have open, for example "what does my Firefox window say?".

### Foreground or background

`background` is the default: windows stay behind yours, and your mouse and keyboard are not touched. `/windows foreground` (or `--windows foreground`, or `HARNESS_WINDOWS`) lets it work in front. `/windows` alone switches between the two.

In the foreground, apps come to the front and are used with your real mouse and keyboard, which also works for apps that ignore background input. It waits while you use another window and goes on when you stop for 2.5 seconds. The browser window comes to the front but does not need your mouse. Esc stops it.

The Windows key works only in the foreground, and only if `command windows` is not under `never` in `prompt.md`, because it can start any command.

### Voice

`/voice` turns the microphone on or off in live mode. It is off at every start. While it is on, a level meter shows next to the input.

- The model hears you directly, there is no separate speech recognition. Speak a request, the answer to a question, or "stop".
- You can talk while it works. It goes on, and when you stop speaking it takes in what you said: a correction or an addition changes the plan, a question is answered on screen, and talk that is not meant for it is ignored. It can misjudge the last one.
- Typed messages during a task are taken in the same way.
- Questions that ask for permission still need a typed `y`.
- It answers in text, not with a voice.
- It uses the default input device of Windows. The model computes only while somebody speaks or a task runs.
- The sound goes only to the model server, which is another PC if you use `--api`. The server keeps it in its temp folder until the live session ends; the session stays open between tasks. If it is killed, files can stay in `%TEMP%\omni_ws_*`.

## Model server

The harness starts the server itself unless you give it an address.

| Option | Variable | |
|---|---|---|
| `--api URL` | `HARNESS_API` | Use a running server |
| `--api-key KEY` | `HARNESS_API_KEY` | API key for that server |
| `--engine DIR` | `HARNESS_ENGINE` | Path to the fork |
| `--models DIR` | `HARNESS_MODELS` | Path to the weights |

To run the server on another machine:

```powershell
# server, in the fork's folder
$env:LLAMA_API_KEY = 'KEY'
python tools\server\agent-serve.py live --models D:\models --host 0.0.0.0 --port 8080

# client
$env:HARNESS_API_KEY = 'KEY'
.\agent.ps1 --api http://HOST:8080
```

For turn mode, use `turn` instead of `live` on the server and add `--turn` on the client. Screenshots and page text are sent to the server, so use HTTPS or a trusted network. Only the fork's servers have been tested.

## Prompt and rules

[prompt.md](prompt.md) holds the system prompt and what the agent may do. Edit it and restart the agent, or keep your own copy and pass it with `--prompt FILE` or `HARNESS_PROMPT`.

```
ask before: paying, deleting, sending, private apps, raising windows, real mouse
never: passwords, captchas, command windows, other folders, programs
---
You are an agent that ...
```

Remove a word to lift that rule. Write `none` for an empty list. Everything below `---` is the system prompt.

| `ask before` | The agent asks you before it |
|---|---|
| `paying`, `deleting`, `sending` | clicks such a button, unless your request mentions it |
| `private apps` | opens a messenger, mail app or password manager you didn't mention |
| `raising windows` | brings a covered app up for a moment to draw or click in it |
| `real mouse` | uses your mouse and keyboard for apps that ignore background input |

| `never` | The agent doesn't |
|---|---|
| `passwords` | type into password fields |
| `captchas` | click or type in CAPTCHAs |
| `command windows` | open terminals or the registry editor |
| `other folders` | read or write files outside `harness-data\workspace` |
| `programs` | write scripts or executables, such as `.ps1` or `.bat` |

The code enforces both lists, and the model is told about the `never` rules. Rules you only write into the prompt are not enforced. `paying`, `deleting`, `sending` and `private apps` go by keywords and can miss something.

Web pages can try to trick the agent. Without `command windows`, `other folders` and `programs` a page that succeeds can run commands on your PC. Passwords you give the agent are stored in its session files and sent to the model server.

## Context

Both modes run with 131,072 tokens. When fewer than 15% are left, the agent summarizes the older steps and keeps the recent ones, the plan, your request and its notes word for word. `/compact` does it at any time; `/compact the prices` also says what the summary should pay attention to. The compaction is ported from [oh-my-pi](https://github.com/can1357/oh-my-pi).

To use less graphics memory, start the server yourself with a smaller `--context`. The agent adapts to it.

## Limitations

- Some apps ignore background input and need the real mouse.
- Drawing (e.g. in Paint) briefly brings the window to the front.
- Apps can take focus for about 0.1 s when they open or receive text.

`harness-data` also holds sessions, logs and the agent's Chrome profile, including any logins. It is git-ignored.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest harness/tests
```

`test_browser.py` opens a Chrome window. `test_new_tabs_while_minimized` currently fails.

## License

[Apache 2.0](LICENSE). `helper/CuaHelper.cs` is ported from CPM-o Desktop, see [helper/NOTICE](helper/NOTICE). `harness/compaction.py` and the prompts in `harness/omp` are from oh-my-pi, see [its license](harness/omp/LICENSE) (MIT).
