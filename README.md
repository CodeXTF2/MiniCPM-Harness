# MiniCPM-Harness

A terminal agent for Windows that drives a browser and desktop apps in the background, using MiniCPM-o 5.5 running locally.

## Setup

Requires Windows, Python 3.12, Chrome and Visual Studio 2022 (C++ and C#).

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.\helper\build.ps1
```

Then build the model server, [our llama.cpp-omni fork](https://github.com/CodeXTF2/llama.cpp-omni), and download the weights: see its [docs/agent-server.md](https://github.com/CodeXTF2/llama.cpp-omni/blob/master/docs/agent-server.md). By default the harness looks for the fork in `..\llama.cpp-omni` and the weights in `models`.

## Usage

```powershell
.\agent.ps1              # turn mode
.\agent.ps1 --live       # live mode: full duplex, faster, less thinking
.\agent.ps1 --no-think   # skip thinking, works in both modes
.venv\Scripts\python.exe -m harness.cli "request"   # single request, no TUI
```

Type a request, or a correction while it works. Esc stops, `continue` resumes, `/help` lists the commands.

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
.\agent.ps1 --live --api http://HOST:8080
```

Use `turn` instead of `live` for turn mode. Screenshots and page text are sent to the server, so use HTTPS or a trusted network. Only the fork's servers have been tested.

## Limitations

- It asks before paying, deleting, sending or opening messaging apps, unless your request mentions it. This is keyword matching, not a security boundary.
- It won't type passwords, solve CAPTCHAs or use a command line.
- File access is limited to `harness-data\workspace`.
- Some apps ignore background input. It then asks to use your real mouse.
- Drawing (e.g. in Paint) briefly brings the window to the front.
- Apps can take focus for about 0.1 s when they open or receive text.

`harness-data` also holds sessions, logs and the agent's Chrome profile, including any logins. It is git-ignored.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest harness/tests
```

`test_browser.py` opens a Chrome window. `test_new_tabs_while_minimized` currently fails.

## License

[Apache 2.0](LICENSE). `helper/CuaHelper.cs` is ported from CPM-o Desktop, see [helper/NOTICE](helper/NOTICE).
