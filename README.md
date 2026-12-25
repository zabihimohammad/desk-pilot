# My AI Agent — Desktop 0.26.0

A modular Windows desktop AI assistant (Codex-style operational agent) with Groq, Gemini, Vaaya, OpenRouter, Custom OpenAI-compatible and local Ollama providers, automatic failover, live monitoring, multi-folder permission-aware file/PowerShell tools, opt-in desktop control, and local conversation/task persistence.

## What's new in 0.26.0

- **Multi-folder access control**: configure multiple allowed folders (Read-Only or Read/Write) in the Workspace tab; anything outside is blocked.
- **Codex-style file & shell tools**: `read_file_range`, `patch_file` (exact replacement with colored diff), `glob_files`, `grep_files` (regex), `copy_move_rename` (approval-gated), `trash_file` (Recycle Bin only), and `run_command` (PowerShell with live output, timeout, emergency stop, sanitized environment, auto-run for read-only commands, and hard blocklist for destructive commands).
- **Git/Snapshot Checkpoint & Rollback All**: creates a checkpoint before multi-step work, shows the cumulative diff in the Actions panel, and provides a one-click **«بازگردانی همه»** button.
- **Opt-in Desktop Control (OFF by default)**: `list_windows`, `capture_screenshot`, `desktop_clipboard`, `open_target`, `desktop_input` with pre-action preview, prompt-injection `[UNTRUSTED_DATA]` isolation, and global emergency stop (`Ctrl+Shift+Esc`).
- **Autonomy, Planning & Budgets**: 3 autonomy levels (default: Ask for everything), scoped approvals (`فقط این‌بار` / `این نشست` / `این الگوی دستور`), `update_plan` TODO checklist, step/time budgets, automatic context summarization, and `AGENTS.md` project instructions.
- **Modern 3-pane RTL UI**: conversation sidebar with search, main chat with drag & drop / SSE streaming / copy & edit last message, right-hand **«اقدامات و تغییرات»** panel with collapsible cards and diff viewer, colored approval dialog with «چرا؟», Command Palette (`Ctrl+K`), Mini floating mode, and system tray notifications.
- **More OpenAI-compatible providers**: Vaaya, OpenRouter, and Custom endpoint URLs, plus optional separate Planner/Executor models.

## What's new in 0.25.0

- **Ask the agent to improve itself from the normal chat.** Press **«🛠 توسعهٔ خود»** (or just write e.g. "این مشکل را حل کن و ارتقا بده" - the app asks whether to use this mode). The app prepares a test copy of its own code, the agent studies and edits it with new read-only source tools, tests are run, and the app then tells you the **real** result and opens the review tab. You still approve running the tests and applying the change; the live app is never modified until you do.
- **RTL chat fixed**: bubbles, lists, tables and labels start from the right; code blocks no longer show stray `class="language-…">` text.
- A bare HTTP 403 (CDN/network block) now triggers failover to your backup provider.
- Tip: self-development works with any model but is much more reliable with a strong tool-calling model; the completion gate and the truthful report exist because small models sometimes skip tools or claim success.

## What was new in 0.24.0

- **Vertical monitoring sidebar** beside the chat (instead of the clipped strip above it): connection and live speed graph, public/local IP, country/ISP, VPN state, CPU/RAM/GPU/VRAM gauges, Ollama, cooldowns, tokens and API limits.
- **The agent can develop itself — with your approval.** Open the **«توسعهٔ Agent»** tab, describe what you want, and the agent builds, edits and tests a staged copy of its own code. You review a colour diff and apply it; the app backs up the old files, checks the new version loads, and offers a restart. Undo from the same tab, with `ROLLBACK_LAST_UPDATE.bat`, or automatically if the new version fails to start. Details and safety rules: `docs/CHANGELOG.md`.

## What was new in 0.23.0

- **Smart model management** — choose provider and model manually; the app switches to a backup provider automatically on timeout, network error, HTTP 429 and 5xx. It never switches on API-key/authentication errors or wrong model names. Priority, enable/disable and cooldowns are configurable (Settings tab). Every switch and its reason is logged. The primary provider is used again automatically once its cooldown ends.
- **No repeated side effects** — failover happens only while waiting for a model reply; tools are never re-run, and finished tool results are passed to the backup model through the history.
- **Ollama** — detects installation and service state, lists installed models, verifies the selected model, checks the model's tool-calling capability, and fails over cloud ⇄ local with the conversation preserved.
- **Live monitoring** (collapsible, off the main chat clutter) — model/provider, connection and latency, download/upload speed, probable VPN/tunnel/proxy, local and public IP, country and ISP, CPU/RAM, NVIDIA GPU/VRAM, Ollama status, session tokens, provider rate limits, cooldowns and agent/tool state. Probes run on background threads.
- **Per-request records** — send time, provider/model, model time, tokens, per-tool times, total time, failover count and reasons ("تاریخچهٔ درخواست‌ها" button in the monitor panel).
- **Security hardening** — see `docs/CHANGELOG.md` (isolated child processes, API keys removed from child environments, `build_id` validation, protected `.agent_data`, full approval dialog, secret-redacting logs).

Earlier features (Markdown/LaTeX chat, Persian RTL layout, Workspace tools with approvals, task checkpoints/recovery, staged self-upgrade, allow-listed app launching and fixed commands) are unchanged.

## Install on Windows

1. Extract the ZIP into a folder.
2. Double-click `install_windows.bat` (Python 3.11+ required; creates `.venv`, installs `requirements.txt`).
3. Double-click `START_AGENT.bat`.

## Upgrade from 0.20.0 (nothing is lost)

1. Close the app. Extract the new ZIP **over** the old folder (or into a new folder and copy `.venv` if you want to keep it).
2. Do **not** delete `.venv`, your Workspace folder (default `%USERPROFILE%\MyAIWorkspace`) or Credential Manager entries.
3. Run `install_windows.bat` again; it only adds the new dependency (`psutil`).
4. Start with `START_AGENT.bat`.

What is preserved: API keys (Windows Credential Manager, service `MyAIAgent`), selected provider/model/workspace (QSettings, `HKCU\Software\MyAIAgent\Desktop`), conversations, tasks and audit log (`<Workspace>\.agent_data\agent.sqlite3`; the new `request_metrics` table is added without touching existing data). New settings (priority list, monitoring) are created with safe defaults on first start. The archive contains no keys, databases or logs.

## Using failover and monitoring

- **Settings tab → «مدیریت هوشمند مدل‌ها و پایش»**: toggle automatic failover, reorder/enable providers, toggle monitoring, public-IP lookup, GPU and refresh interval.
- A provider is used as a backup only if it has an API key (Ollama needs none) and is enabled. Models for backups come from each provider's last selected model.
- The bar above the chat shows `Provider · model`, a connection dot and a notice such as "پشتیبان فعال: Gemini". Press «پایش ▾» to open the panel.
- Logs: `%LOCALAPPDATA%\MyAIAgent\logs\agent.log`: the full trace, including prompts, model replies and file contents (API keys are redacted; rotates at 20 MB x 5). Startup failures: `startup.log` in the same folder.

## Privacy notes

- Public IP / country / ISP require contacting `ipinfo.io` (fallback `api.ipify.org`), which sees your public IP. Turn it off in Settings; no request is then made.
- No API key is shown in the UI after entry, written to logs, or passed to child processes started by tools.

## Limitations — read before relying on it

- **Not verified against live services.** No API keys or Ollama installation were available during development. Failover, Ollama tool calling and rate-limit parsing are tested against local mock servers that follow the documented wire formats, plus unit tests. Verify with your own keys.
- Gemini: when a conversation that started on another provider continues on Gemini, function calls get Google's documented placeholder thought-signature (`skip_thought_signature_validator`). This is unverified against the live API; if Gemini rejects such a continuation the request fails and the error is shown.
- HTTP 401/403 are treated as authentication/access errors and never trigger failover — this includes some network-path blocks that answer 403.
- A backup that cannot call tools (text-only Ollama model) answers without tools; the activity log says so.
- Rate-limit display works only for providers that send `x-ratelimit-*` headers (Groq does; Gemini does not).
- GPU metrics need `nvidia-smi` (NVIDIA only). VPN detection is a heuristic from interface names and proxy settings and can miss split tunnels or app-level tunnels.
- Windows-specific parts (Credential Manager, system-proxy detection, `.bat` installers, hidden `nvidia-smi` window) could not be exercised on Windows here. The GUI was smoke-tested headlessly (offscreen), not visually on a desktop.
- `run_workspace_command → run_tests` and `validate_package_upgrade` execute Python code from the Workspace/staged project with your privileges (the approval dialog says so). Approve only for code you trust. A true OS sandbox is still future work.
- **Self-development limits.** The agent edits code through a language model: results depend on the model, tests only prove what the tests cover, and a change can be correct in tests yet wrong in the GUI. That is why you review the diff, why every apply is backed up, and why rollback exists. Applied updates take effect after a restart. The apply/rollback logic was verified on a copy of the project on Linux with the real tools; the restart/relaunch path and the Windows `.bat` flow were not run on Windows. Edits to files outside `src/`, `tests/`, `docs/`, `README.md`, `pyproject.toml`, `requirements.txt` are ignored by design.
- Python code execution by the agent, browser automation and desktop control are not implemented.

## Development

```
pip install -r requirements.txt pytest
python -m pytest -q        # 280 tests (+ end-to-end send); UI tests run headless (QT_QPA_PLATFORM=offscreen)
```

See `docs/ARCHITECTURE.md`, `docs/ROADMAP.md` and `docs/CHANGELOG.md`.
