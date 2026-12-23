# Advanced: Agents, Command Line, Cross-Platform

**English** | [简体中文](ADVANCED.zh-CN.md)

You don't need this page for normal use. The standalone assistant described in the [README](../README.md) is enough.

## Ears and a mouth for Claude Code, OpenCode, Codex and Gemini CLI

**We don't recommend using it as a voice shell around an agent to operate your computer.** Every step takes a full loop: the agent thinks → decides which tool to call → waits for the tool to return → thinks again. Even “往下翻一点” (scroll down a bit) goes through the whole loop, and the wait is painful. If you want fast actions, use the standalone assistant in the README.

There is only one case where connecting it is worthwhile: you are already writing code with an agent and want to talk to it instead of typing. The agent is then its own brain, and **no key is needed**. If `desktop_status` shows `planner.mode = "agent_native"` and `key_required = false`, everything is normal.

```powershell
python path\to\CangjieVoice\install.py --dry-run   # Preview which config files will change
python path\to\CangjieVoice\install.py             # Register MCP + install the skill (backs up to *.bak-agentvoice before changing anything)
python path\to\CangjieVoice\install.py --remove    # Undo
```

macOS / Linux: `python3 /path/to/CangjieVoice/install.py`. The command registered for each agent is `av` in the repository (the installer runs `chmod +x` on it automatically). Windows registers `av.cmd`.

- MCP is registered with: Claude Code (`~/.claude.json`), opencode (`~/.config/opencode/opencode.json`), Gemini CLI (`~/.gemini/settings.json`), Codex (`~/.codex/config.toml`).
- The `agent-voice` skill is installed into each agent's skills directory (including pi).
- To use it, say “进入语音模式” (enter voice mode) to the agent. The first call to a voice tool opens the floating window and starts the service automatically (about 10 seconds).
- One-phrase start: say “启动 CangjieVoice” (start CangjieVoice) to the agent. This opens the floating window, starts the voice service and goes straight into listening for conversation, all in one step. You don't need to start it first and then say “开始语音” (start voice) separately.

MCP tools: `voice_reply(text)` speaks, then listens · `voice_say(text)` only speaks · `voice_listen()` only listens · `voice_status()` · `voice_history(limit, agent)` fetches the conversation history.
Command-line equivalents: `av reply "…"` · `av say "…"` · `av listen` · `av status` · `av start` · `av history [--limit N] [--agent NAME]`.

Once connected, switch to External Agent mode (「外部 Agent 模式」) in the floating window or on the settings page. What it hears then goes to the agent and is no longer handled by the fast brain on your computer.

## Behavior

- **Always listening**: no key press needed. But what it hears is passed to an agent only while that agent is in a voice conversation (it made a call within the last 60 seconds). When you are talking to other people or using a voice input method, nothing is sent. Speech that has been queued for more than 30 seconds is dropped.
- **Barge-in at any time**: when you start talking while the agent is speaking, it goes quiet first. If it confirms that you really are talking, it stops and passes your words to the agent. If you only coughed or bumped the desk, it carries on speaking.
- **Echo cancellation**: WebRTC AEC3 (from the livekit package). There are two more safety nets: a recognition result that closely overlaps what the agent just said is dropped as echo, and a single English word that pops up while the agent is speaking is dropped as noise.
- **One per computer**: the floating window is single-instance. The service is independent of the agent's process tree (started through WMI on Windows, and in a new session with `start_new_session` on macOS / Linux), so it is not taken down when the agent exits. Closing the floating window also shuts down the service it started (`taskkill /T` on Windows; on macOS / Linux, `SIGTERM` is sent to the service's process group).
- **Conversation history (persistent)**: user speech that actually entered a conversation (including interruptions) and agent replies are saved to `history/YYYY-MM-DD.jsonl` (structured) and `history/YYYY-MM-DD.md` (divided by session). The service reloads the current day's history when it starts. The endpoints are `GET /history?limit=&agent=&session=current&format=json|md`, and `new_session` / `clear_history` on `POST /control` (this clears only the in-memory view and does not delete files). In the floating window, click “记录 ▾” (History ▾) to expand the current session, where you can copy it or start a new one. `server.py --no-history` writes nothing to disk, and `--history-dir` changes the directory. `history/` is already in `.gitignore`. The MCP tool `voice_history` and the command `av history` return a Markdown summary and the path of the day's `.md` file. If the service is not running, they read the day's JSONL directly and do not start the service.
- **Privacy**: all recognition runs on your computer. Results go only to the agent currently in a voice conversation and are not uploaded. Nothing is written to disk except the conversation history files above (no audio is saved).
- **Direct mode thinks and remembers**: if you want something done, it does it right away; if you want advice, it thinks before it speaks. It remembers things you have told it (stored locally in `memory.json`; say “忘掉……” (forget …) to delete them). In this mode, your words, screenshots when needed, names in folders, and the contents of files you specifically ask it to read are sent to the model service you configured yourself.

## Desktop control from the command line (`desktop/`)

Operate the computer's interface with a single sentence. **Core idea: a background assistant with its own keyboard and mouse that stays out of your way.** Web tasks (posting and uploading to Xiaohongshu, filling in web forms, searching and so on) go through `desktop_web`, a separate background browser driven over CDP using only the standard library. By default it is headless and silent, with no pop-ups and no taking over the keyboard or mouse, and `DOM.setFileInputFiles` uploads files from Arke/Explorer folders directly with no dialogs. Local apps use `mode=background` first (direct background calls through the Windows UIA Pattern `Invoke/SetValue`, plus `PostMessageW`). `drive` mode has built-in activity protection using `GetLastInputInfo` (it blocks automatically if the user has touched the keyboard or mouse in the last 1.5s, and never grabs the mouse). **No API key is needed when it is installed as MCP for an external agent**: `desktop_web` / `desktop_click_element` / `desktop_upload_files` / `desktop_explorer` / `desktop_fill_form` / `desktop_type` / `desktop_act` are driven directly by the host agent, and the fast path of `desktop_run` (opening apps/URLs/folders, scrolling, pinning a window on top, shortcuts, filling in forms automatically) needs no key either. If the fast path does not match and no built-in model is configured, `desktop_run` returns a `handoff` (the foreground window's `title`/`process` + the first 5 `candidates` + a suggested next step) for the host agent to take over. The built-in vision planner is optional and can be enabled only when **running on its own without an external agent**. It is **fully decoupled** from the voice service: `server.py` is still purely a voice bus, and `desktop/` only consumes it through `/listen` and `/say` on `127.0.0.1:8765`. It depends only on the standard library and numpy.

### Configuring the optional built-in planner

This applies only to the optional case of complex vision planning with `python -m desktop run` / `desktop_run` **running on its own without an external agent**. None of it is needed when connected to an external agent through MCP.

- Environment variables (all optional): `DEEPSEEK_API_KEY` (needed only when this planner is enabled), `DEEPSEEK_BASE_URL` (default `https://api.deepseek.com/v1`), `DEEPSEEK_MODEL` (default `deepseek-flash`; for gateways such as Bailian (百炼), set it to `deepseek-v4.1-flash-1214` and set `DEEPSEEK_BASE_URL` to the gateway's OpenAI-compatible address). Without a key, all MCP tools and the fast path still work as usual, and when the fast path does not match, a handoff is returned to the host agent.

### Usage

```powershell
python -m desktop doctor                                   # Diagnose: backend, planner (keys are not shown; agent_native, no key needed, if not configured), voice bus
python -m desktop run --text "往下滚"                      # ("scroll down") Default dry-run: only reports what it would do
python -m desktop run --text "搜索 天气" --mode drive       # ("search weather") Really operates the mouse and keyboard
python -m desktop run --voice --mode drive                 # Voice loop: speak a command → act → read out the result; say “结束桌面控制” (end desktop control) to exit
python -m desktop act "click #1" 'type "你好"' --mode drive # Run DSL directly (one line per argument; "你好" means "hello")
python -m desktop run --fake --text "搜索 天气" --mode drive # Offline fake backend + fake planner
python -m desktop mcp                                      # stdio MCP: desktop_observe / desktop_run / desktop_act / desktop_status
```

- Modes: `dry-run` (default; does not touch the mouse or keyboard) · `background` (does not take focus: PostMessageW on Windows; on Linux X11, only type and press without modifier keys; not supported on macOS) · `drive` (real input injection) · `guide` (only tells you, does nothing).
- Confirmation: in an interactive terminal, the command line asks `[y/N]`. With `--voice`, you confirm by voice (it goes ahead only if you say “确认” (confirm)). MCP has no confirmation channel, so any action that needs confirmation is refused. L1 actions (download-and-run, privilege escalation, formatting and so on) are never allowed under any circumstances.
- Look carefully before clicking: when clicking by coordinates, the model must copy down the text on the target, and the program compares it with what the user said. If the only difference is a key character (冬季度报表 (winter quarter report) / 雪季度报表 (snow quarter report)), it does not click. If it still can't find the target after one round of looking, it asks the user. Homophone typos do not count as a difference.
- The floating window has `contentProtected` set: it never appears in any screenshot or screen recording, so it does not block the planner's view. If the target is right underneath it, it moves out of the way before the click and then comes back.
- Emergency stop: on Windows / macOS / Linux X11, press Esc twice within 0.6 seconds.
- Measured (on a local Windows machine, 2520×1680, dry-run): screenshot + PNG encoding takes about 210 ms, and fast path routing about 1 ms. **Not tested**: real API calls and time to first token for the optional built-in planner (you need your own API key), real input injection in drive/background modes, and the Linux backend (only cross-platform imports and offline tests of pure functions were done).

## Cross-platform

| | Windows | macOS | Linux |
|---|---|---|---|
| Launch command | `av.cmd` | `av` | `av` |
| Virtual environment Python | `.venv\Scripts\pythonw.exe` / `python.exe` | `.venv/bin/python3` → `.venv/bin/python` → system `python3` | Same as macOS |
| Floating window | `target/release/cangjievoice.exe` | `target/release/bundle/macos/CangjieVoice.app/Contents/MacOS/cangjievoice`, otherwise `target/release/cangjievoice` | `target/release/cangjievoice` |
| Service started by the floating window | No console window (`CREATE_NO_WINDOW`) | Separate process group (`process_group(0)`) | Same as macOS |

- `av` (POSIX shell) looks for `.venv/bin/python3`, `.venv/bin/python`, `.venv/Scripts/python.exe` (Windows Git Bash) and the system `python3`, in that order.
- The floating window looks for the project root in this order: the environment variable `AGENTVOICE_HOME` → searching upward for `server.py` from the folder containing the executable (on macOS it goes all the way up from `CangjieVoice.app/Contents/MacOS/`) → searching upward from the current working directory. Installed copies (built by `packaging/*/build.sh`) carry everything inside and need no project folder. They keep models, history and logs in the user's own folder:
  - macOS: `~/Library/Application Support/AgentVoice`, settings included
  - Windows: `%LOCALAPPDATA%\AgentVoice`, with settings in `%APPDATA%\AgentVoice`
  - Linux: `~/.local/share/agentvoice`, with settings in `~/.config/agentvoice`
- The Tauri identifier is `local.agentvoice.desktop`, and the icons include `icon.ico` / `icon.icns` / `icon.png`.
- **Tested on Linux so far**: on GitHub's Ubuntu 22.04 machine it builds, installs, opens and loads the speech models. The microphone, speaking and controlling the computer have not been tried on a real machine. Building from source needs `libwebkit2gtk-4.1-dev`, and `sounddevice` needs the system's PortAudio (`libportaudio2`); the `.deb` brings in the libraries it needs to run.
