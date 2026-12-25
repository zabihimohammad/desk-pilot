# Changelog

## 0.32.0

### Parallel read-only workers (off by default)
- New `delegate_tasks` call: the main model splits a file investigation into 2-4 tasks, up to 3 run at once.
- Workers only have read tools, cannot delegate further, and are limited to 6 steps / 120 s each.
- A failed worker is reported without discarding the others. No file editing in parallel.
- Offered only when file tools are selected for the request, and never in self-development mode.

## 0.31.0

### Multiple accounts per provider
- Settings tab: up to 5 extra accounts/projects per cloud provider, stored in Windows Credential Manager.
- Each account has its own cooldown. A 429 moves to the next account; timeouts, network and 5xx errors skip the provider's other accounts.
- With automatic failover off, only accounts of the chosen provider and model are used.
- Independence of quotas is declared by the user; the app cannot verify it. There is no quota prediction yet: switching happens after a 429.
- The Planner model uses the main key only.

## 0.30.2

### Recovery and reliability
- Resuming a task no longer repeats the system prompt (checkpoints from older versions are repaired too).
- A failing Planner model falls back to the main router instead of ending the run.
- A stream that ends without `[DONE]`/`finish_reason`, or carries an error event, is an error. The desktop agent path does not use streaming yet.
- Checkpoints are written on the worker thread before each tool runs, so an interrupted call is marked "outcome unknown" and not silently repeated.

## 0.30.1

### Tool-call safety
- Only tools whose schema was sent with the request can run. Before, any registered tool the model named was executed, including in zero-tool turns.
- Broken JSON, non-object arguments or missing required fields are returned to the model as errors; nothing is executed (before, broken JSON became `{}`).
- A leaked marker such as `read_file<|channel|>commentary` is repaired only when the remaining name is an offered tool.
- Invalid names are kept out of the stored tool-call transcript, so providers do not reject the next request.
- A provider-side `tool_use_failed` (Groq) is retried once on the same model.
- The run stops after 3 consecutive turns containing only invalid calls.

## 0.26.0

### File, Shell & Checkpoint capabilities
- Multi-folder `Workspace` access control (`FolderAccessMode.READ_ONLY` / `READ_WRITE`) configurable in UI.
- New tools: `read_file_range`, `patch_file` (unified diff + CRLF-aware atomic replace), `glob_files`, `grep_files`, `copy_move_rename`, `trash_file` (Windows Recycle Bin via `SHFileOperationW`, never permanent delete), and `run_command` (PowerShell with destructive blocklist, read-only auto-run, live output, timeout, emergency stop, and sanitized env).
- `GitCheckpointManager`: automatic pre-task checkpoint (Git or snapshot fallback), full-session diff, and «بازگردانی همه».

### Opt-in Desktop Control (OFF by default)
- `list_windows`, `capture_screenshot`, `desktop_clipboard`, `open_target`, `desktop_input` gated behind `DesktopControlState` (default OFF) and `Ctrl+Shift+Esc` emergency stop, with `[UNTRUSTED_DATA]` prompt-injection wrapping.

### Autonomy, Planning & Models
- `AutonomyLevel` (`ask_all`, `auto_edit`, `sandbox_auto`), `ApprovalScope` (`once`, `session`, `command_pattern`), `update_plan` TODO tool, `AgentBudget` (step + time limits), `AGENTS.md` loader, automatic history summarization.
- Added `VaayaProvider`, `OpenRouterProvider`, `CustomOpenAIProvider`, SSE streaming (`generate_stream`), and separate Planner/Executor model support.

### Modern 3-pane RTL UI
- Conversation sidebar with search, live «اقدامات و تغییرات» panel with collapsible output cards & diff tab, `ApprovalDialog` with colored diff and «چرا؟», Command Palette (`Ctrl+K`), drag & drop files, mini floating mode, and system tray notifications.

## 0.25.0

### Chat-driven self-development now works reliably
Field report: asked in chat to "upgrade yourself", the agent never called a tool, searched the Workspace for a non-existent `chat.html`, and claimed "changes applied". Causes and fixes:
- The agent could not see its own code (it lives outside the Workspace) and did not know it is a PySide6 app. New read-only tools `list_app_source`, `search_app_source`, `read_app_source` (line ranges, installed or staged copy; allow-listed text source only - never `.env`, `.venv`, backups or data) and a built-in description of its own architecture.
- **«🛠 توسعهٔ خود» mode** (button beside Send, or auto-detected from phrases such as "ارتقا بدهی" - the app asks first; plain questions like "do you have self-upgrade?" never trigger it): the app itself stages the build, gives the model the exact `build_id` and workflow, and keeps your stored conversation free of those instructions.
- **Completion gate:** the model may not end the task on prose alone; the app checks the real build state and sends it back (up to 4 times) until files are edited and validated.
- **Truthful final report:** after every session the app states what actually happened (no changes / edited but not validated / ready to review) regardless of what the model claimed, and opens the review tab when ready.
- Edits to the staged copy (`replace_in_upgrade_file`, `write_upgrade_file`) are pre-approved for that session only (audited as `tool.auto_approved`); running tests and applying the result still need your approval.

### Chat display
- Persian chat is now truly right-to-left: every bubble starts at the right edge, labels, paragraphs, lists and tables are explicitly RTL; code stays left-to-right. Fixed stray `class="language-…">` text that appeared before every code block (present since 0.18).

### Provider errors
- A bare `HTTP 403 Forbidden` without an API error code (typical CDN/WAF block, seen twice in a row on Groq before working again) now fails over to the backup provider. Real permission errors (with an error code) are still never retried elsewhere.

### Tests
- 225 automated tests.

## 0.24.0

### New sidebar (UI)
- The monitoring panel is now a **vertical sidebar beside the chat** (open by default; toggle with «▣ پایش»). It is built from compact cards - connection (status pill + live download sparkline), network identity (public IP, country/ISP, local IP, VPN/tunnel/proxy), hardware (CPU/RAM/GPU/VRAM gauges that turn amber/red), models and services (agent state, Ollama, cooldowns) and usage (tokens, API limits) - and scrolls, so no value is clipped. Fixes the cut-off text of the 0.23.0 top panel.

### The agent can now develop itself (with your approval)
- New tab **«توسعهٔ Agent»**: describe a feature or fix; the agent stages a copy of its own source, edits it, adds tests and validates it. You review a colour diff and only then apply it.
- New tool `replace_in_upgrade_file` (exact, unique text replacement; CRLF-aware) so large files such as `desktop.py` no longer have to be rewritten whole. Agent iteration limit raised from 8 to 16 for multi-file work.
- `validate_package_upgrade` now records SHA-256 hashes of what was tested; **only exactly that content can be applied** - editing a file after validation blocks apply.
- Applying (UI-only, never an agent tool): allow-listed paths only (`src/`, `tests/`, `docs/`, `README.md`, `pyproject.toml`, `requirements.txt`); `launch.py`, `rollback.py` and the installers can never be replaced; changes to security/upgrade code need an extra confirmation. Syntax is checked first, every overwritten file is backed up to `<install>/.update_backups` (outside the Workspace, unreachable by agent tools), and after writing, the new tree must import its UI in a fresh interpreter or it is rolled back automatically.
- Safety nets: in-app **«بازگردانی آخرین به‌روزرسانی»**, `ROLLBACK_LAST_UPDATE.bat` / `rollback.py` (standard library only), and automatic rollback + relaunch by `launch.py` if a freshly applied update cannot start (disarmed 10 s after a successful start).

### Fixes
- Startup crash `Unsupported provider: Ollama` (see 0.23.0 notes) fixed in `CredentialStore`.

### Tests
- 196 automated tests, including a full real-tools upgrade cycle on a copy of the project (stage, edit, validate, apply with the real import check, roll back).

## 0.23.0

Consolidates the work planned as 0.21–0.23 into one release.

### Smart model routing
- New `core/routing` package: error classification, per-provider cooldown with exponential back-off, user-defined provider priority, and a `ProviderRouter` used by the agent loop.
- Automatic failover only for timeouts, network errors, HTTP 429, HTTP 5xx, invalid gateway responses and an unreachable local Ollama. API-key/authentication errors (401/403), unknown model names (404/model_not_found) and invalid requests never cause a switch; they are shown to the user.
- `Retry-After` is honoured for 429 cooldowns. After the cooldown the primary provider is tried first again and a "recovered" event is logged.
- A switch can only happen while waiting for a model response. Tools run after a response and are never replayed because of a failover; completed tool results travel along in the conversation history.
- Conversation history is provider-neutral; Gemini-only fields (`_gemini_parts`) are stripped for other providers, and Gemini receives a documented placeholder signature for function calls that originated elsewhere.
- The manually chosen provider/model is always the first choice. Backup order and enable/disable are configurable in Settings; failover can be switched off.
- Every switch is written to the activity log and to the audit log (`route.failover`, `route.cooldown_skip`, `route.recovered`, `route.no_tools`).

### Ollama
- Detects installed/running state, lists installed models, checks that the selected model exists (`ollama pull` hint otherwise) and reads `/api/show` capabilities.
- Native tool calling when the model reports the `tools` capability; otherwise tools are disabled for that call and the answer is text-only. Tool results are now flattened into the prompt for text-only models (before, they were silently dropped).
- Cloud → Ollama and Ollama → cloud failover, with history preserved.

### Live monitoring (chat page)
- Model status bar (provider · model, connection dot, active backup notice) and a collapsible monitoring panel: connectivity and latency, download/upload speed, probable VPN/tunnel/proxy, local and public IP, country and ISP, CPU/RAM, NVIDIA GPU/VRAM, Ollama state and model count, session tokens, provider-reported rate limits, cooldowns and agent/tool state.
- All probes run on two background threads; the UI thread only receives snapshots through a Qt signal. Threads stop on exit.
- Public-IP lookup contacts ipinfo.io (fallback ipify) and can be turned off in Settings.

### Request timing and usage
- Every request records: local send time, provider, model, model time, input/output tokens, per-tool durations (approval wait excluded), total time, failover count and reasons. Stored in the new `request_metrics` table (additive migration) and viewable in "تاریخچهٔ درخواست‌ها".

### Security hardening (from the 0.20.0 review)
- Fixed commands now run with `python -I` so Workspace files such as `pip.py` cannot shadow modules; git runs with `core.fsmonitor=false`; child processes receive a sanitised environment without API keys/tokens/`PYTHON*`.
- `run_tests` and `validate_package_upgrade` descriptions now state clearly that they execute Python test code.
- `build_id` must match the generated format (blocks path traversal); staged writes verify containment before creating directories.
- The internal `.agent_data` folder is invisible to all tools; directory listings skip protected/escaping entries instead of failing.
- Approval dialog shows the complete arguments (scrollable) with size and SHA-256, and approval targets now name the application/command/build instead of "workspace".
- Built-in apps launch from System32/SystemRoot, not the current directory.
- Rotating, secret-redacting log file at `%LOCALAPPDATA%\MyAIAgent\logs\app.log`.

### Fixes
- Startup no longer crashes with `ValueError: Unsupported provider: Ollama` when Ollama was the last selected provider (the same bug could also break sending a message or "check connection" with Ollama). Local providers now simply have no stored key.

### Tests
- 181 automated tests (was 81), including real-socket tests against local mock servers.

## 0.20.0

- Added approval-gated desktop application launching for a small built-in allowlist and explicitly trusted executable paths.
- Added approval-gated fixed Workspace commands for Python version, package inventory, tests, compilation, and Git status.
- Kept command execution shell-free, argument-free, bounded by timeouts, and restricted to the active Workspace.
- Exposed the new operations to the cloud-model tool loop with strict JSON schemas and system guidance.
- Did not add arbitrary PowerShell/CMD execution, process termination, administrator elevation, or writes outside the Workspace.

## 0.19.0

- Added a staged self-upgrade pipeline with source snapshot, guarded staged-file editing, automatic backups, compile/test validation, and candidate ZIP packaging.
- Added read-only system inspection and process listing tools.
- Added Workspace filename-pattern search.
- Registered the new tools with explicit schemas and approval policy.
- The running installation is never overwritten by the self-upgrade tools.

## 0.18.0

- Added local Ollama provider with model discovery and non-streaming chat.
- Added Persian RTL chat layout and LTR code formatting; select installed Vazirmatn/Noto Sans Arabic/Tahoma/Arial fonts automatically.
- Added safe cloud-to-local fallback for generation errors; the fallback does not receive tool schemas and does not replay completed actions.
- Ollama mode does not require API credentials. Tool calling and vision remain disabled for Ollama.


## 0.17.0
- Added safe Markdown rendering in chat: headings, emphasis, lists, links, fenced code, and real tables.
- Added inline and display LaTeX rendering for common mathematical expressions using embedded PNGs.
- Kept HTML input disabled in Markdown parsing to prevent assistant content from injecting arbitrary HTML.
- Added renderer tests for tables, formulas, emphasis, and HTML escaping.


## 0.16.0
- Moved provider, model, API-key, key-save/import, and connection-refresh controls out of the main window into a dedicated Settings tab.
- Replaced terminal-like plain-text chat output with a rich-text conversation view and distinct user, assistant, tool-result, connection, and error bubbles.
- Added right/left bubble alignment, clearer typography, increased message spacing, and font fallbacks for Chinese/CJK characters.
- Simplified the main header and composer labels while preserving conversation history, Workspace, activity/audit, task recovery, and provider workflows.
- Kept the API key controls and model picker functional; their actions are now accessed from Settings rather than the chat surface.


## 0.15.0
- Added a searchable audit-log view in the Activity tab, with event-name filtering and structured payload display.
- Expanded tool execution audit events to record starts, denials, failures, approvals, and successful completions without recording file contents or API keys.
- Added a defensive pending-approval inspection API; callers receive copies so inspection cannot mutate the pending operation.
- Extended SQLite audit queries with optional event-name, task, and conversation filters.
- Preserved the existing provider/model selection, Workspace, and explicit checkpoint recovery flows.


## 0.14.0
- Restored a clear, always-visible editable model selector and added an explicit model-list refresh action.
- Moved Workspace file actions into their own tab to reduce visual clutter while retaining all actions.
- Added task checkpoint persistence to the live Agent execution path.
- Added an explicit recovery panel for failed tasks with checkpoints; recovery requires user confirmation.
- Preserved provider/model/conversation metadata for task recovery.
- Reduced minimum window dimensions and improved model dropdown usability.

## 0.13.0

- Reorganized the desktop UI into clear sections for provider/model credentials, Workspace tools, conversation history, and message composition.
- Added Persian right-to-left layout and consistent spacing, typography, colors, focus states, and button hierarchy.
- Moved activity and task history into a dedicated tab so the conversation view has more usable space.
- Preserved existing UI actions and application data paths; no database or credential migration.

## 0.12.0

- Added bounded, JSON-safe durable task checkpoints (2 MB maximum) to SQLite-backed task metadata.
- AgentEngine can emit versioned checkpoints after completed tool batches, including conversation history and step summaries.
- Added explicit recovery/requeue for interrupted tasks with a saved checkpoint; no task resumes automatically.
- Added tests for checkpoint emission, restart persistence, explicit requeue, and refusal to requeue without a checkpoint.

## 0.11.0

- Added read-only `file_info` tool to inspect workspace file/directory type, size, and modification time.
- Added `create_directory` with explicit approval and workspace-boundary validation.
- Changed `write_file` to use same-directory temporary files and atomic replacement; failed replacement leaves the previous file intact and removes temporary files.
- Added the new tools to AgentEngine function schemas for both supported providers.
- Added regression coverage for approval gates, path boundaries, atomic-write failure recovery, and tool-schema exposure.

## 0.10.2

- Fixed Gemini function declarations by recursively translating JSON Schema into Gemini Schema format, removing unsupported `additionalProperties`, and using Gemini-compatible uppercase type names.
- Increased HTTP request timeout from 30 to 60 seconds.
- Added actionable Gemini 429 quota guidance, including the distinction between API keys and project-level quota.
- Added regression coverage for nested object and array schemas.

## 0.10.1

- Replaced the full PySide6 meta-package with PySide6-Essentials. The current GUI imports only QtCore, QtGui, and QtWidgets, so optional WebEngine, PDF, and Addons bundles are unnecessary. This substantially reduces installation and temporary disk-space requirements.
- Updated Windows installer diagnostics to call out Errno 28 / no-space-left failures separately from network failures.


## 0.10.0

- Fixed provider model-picker contamination: Groq and Gemini catalogs are cached separately and tagged with their originating provider.
- Prevented delayed model-discovery results from replacing the currently selected provider's model list.
- Restored provider-specific model preferences without injecting stale model IDs into another provider's picker.
- Updated Gemini discovery to filter retired/legacy model IDs (including Gemini 1.x/2.x, deprecated 3.5/3.7 Flash and 4 Argon) and image/audio/live/embedding-only models.
- Updated Gemini default and preference order to current conversational models, preferring `gemini-3.8-flash` and current Gemini 4 models when available.
- Added targeted Gemini model-not-found guidance and provider-catalog regression tests.


## 0.9.0

- Added persistent task records to SQLite, including task metadata, results, and errors.
- Added startup recovery: tasks left queued/planning/running/awaiting approval are marked failed with an explicit interruption reason; they are never silently resumed.
- Added a saved-conversation selector to the desktop UI and restoration of prior user/assistant context.
- Added explicit refresh of saved conversations and restoration when switching Workspace databases.
- Preserved existing SQLite data through additive schema creation; no destructive migration.
- Added restart/recovery tests for conversations and tasks.

## 0.8.0

- Added bounded multi-step agent orchestration and Groq/Gemini function calling.
- Added explicit approval for write operations and cooperative stop.
