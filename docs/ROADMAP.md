# Roadmap

- [x] M0 — Core foundation: provider/tool contracts, workspace boundary, permissions, registries, tests.
- [x] M1 — Application services: conversations, task lifecycle, event bus, SQLite persistence, bootstrap.
- [x] M2-preview — Clickable desktop shell and first provider adapters (Groq and Gemini); background request worker and conversation UI.
- [x] M2-preview.1 — Windows Credential Manager storage, legacy `.env` key import, remembered app preferences, and incremental runtime dependency installer.
- [ ] M2 — Production provider layer: streaming, cancellation, retries/backoff, advanced model routing, robust error normalization.
- [x] M2-preview.2 — Live Groq model discovery, chat-model filtering, stale-model replacement, and provider-specific model preferences (0.6.0).
- [x] M2-preview.3 — Unified Groq/Gemini model discovery, Gemini generateContent capability filtering, stale-model replacement, and header-based Gemini API-key authentication (0.7.0).
- [x] M2-preview.4 — Provider-isolated model catalogs, race-safe model refresh, and current Gemini chat-model discovery (0.10.0).
- [x] M3-foundation — Workspace file listing, UTF-8 read/search, approved file writes, one-time approval tokens, event audit records, path and size boundaries.
- [x] M3.1-preview — File metadata inspection, approved directory creation, atomic file replacement, and regression coverage (0.11.0).
- [ ] M3.1 — OS-isolated Python execution sandbox and full approval center.
- [x] M3.1-preview.2 — Structured tool audit events, event filtering, and desktop audit viewer (0.15.0).
- [x] M4-preview — Dedicated Settings tab and chat-bubble conversation UI with CJK font fallbacks (0.16.0).
- [x] M4.1 — Markdown tables, formatted text/code, and common inline/display LaTeX in chat (0.17.0).
- [ ] M4 — Conversation sidebar, approval center, full Markdown/code rendering, packaging/installer.
- [x] M5-core — Shared multi-step AgentEngine, Groq/Gemini function calling, bounded iterations, Workspace tool execution, explicit write approvals, and cooperative stop (0.8.0).
- [x] M5.1-foundation — Durable conversations and task records, conversation restoration, and safe startup recovery for interrupted tasks (0.9.0).
- [x] M5.1-preview — Durable, bounded checkpoints, AgentEngine checkpoint callbacks, and explicit requeue after interruption (0.12.0).
- [x] M5.1-preview.2 — Live AgentEngine checkpoint persistence, explicit recovery panel, and saved provider/model context (0.14.0).
- [ ] M5.1-next — Persistent agent-step traces, provider-safe resume orchestration, retry policy, and streamed events.
- [ ] M6 — Browser automation, MCP/plugins, release hardening.

The 0.14.0 release keeps the model selector visible, restores saved per-provider model choices before catalog refresh, moves Workspace actions into a dedicated tab, and connects live AgentEngine checkpoints to explicit user-confirmed task recovery. The 0.13.0 release reorganizes the desktop interface into a right-to-left Persian layout; the model selector remained in source but its saved non-default choice could be hidden until catalog refresh, fixed in 0.14.0. The 0.12.0 release adds durable task checkpoints and explicit requeue support. It does not automatically resume an interrupted provider call or replay tools; the UI/service layer must restore and validate checkpoint history before execution. The 0.11.0 release adds approved directory creation, file metadata inspection, and atomic text-file replacement. Python execution remains disabled until OS-level isolation is available. The 0.10.2 maintenance release fixes Gemini function-schema compatibility and improves network timeout/quota diagnostics. The 0.10.1 maintenance release reduces Windows installation size by using PySide6-Essentials. The 0.10.0 desktop release adds provider-isolated model catalogs and current Gemini model discovery. The 0.9.0 desktop release restores saved user/assistant conversation context and task history from SQLite. It deliberately does not resume interrupted model/tool calls: pending approvals and in-flight operations must be reviewed and explicitly restarted. The application still does not execute arbitrary Python, control other applications, or browse autonomously.

The 0.15.0 release adds a persistent, filterable audit viewer and more complete tool-execution lifecycle events. Pending approval inspection returns defensive copies. Arbitrary Python execution remains disabled because a dependable OS-level sandbox is not yet implemented. Browser automation and MCP integrations remain future work.


The 0.17.0 release adds Markdown and common LaTeX rendering to the 0.16.0 chat-bubble interface. Math rendering uses Matplotlib MathText; unsupported advanced TeX constructs fall back to readable source text. A separate conversation sidebar remains future work.


## 0.18.0

The 0.18.0 release adds a selectable local Ollama chat provider, dynamic local model discovery, safe cloud-to-local fallback after generation errors, and Persian RTL chat rendering. Ollama tool calling and vision remain disabled pending dedicated validation.


## 0.19.0 delivered

- Staged self-upgrade workflow: snapshot, guarded file changes, per-file backups, compile/test validation, and candidate ZIP.
- Read-only system/process inspection and Workspace filename search.
- Mutating/execution tools remain approval-gated; active installation is never overwritten.

## Next candidates

- A dedicated update review screen with diff preview and one-click apply after closing/restarting the app.
- Optional hardware metrics through psutil and GPU vendor tooling when installed.
- Explicit allowlisted application launch and file-operation tools, each behind approval.
- Persistent project notes and upgrade history.
- Sandboxed Python execution and dynamic tool registration only after a stronger isolation boundary is available.


## 0.23.0 delivered

- [x] Smart provider routing with failover, cooldown, priority and audit events.
- [x] Ollama detection, model availability checks, capability-gated tool calling.
- [x] Live monitoring panel and per-request timing/token records.
- [x] Security hardening from the 0.20.0 review.

## Next candidates

- Validate Gemini/Groq/Ollama behaviour against live accounts in CI (needs keys).
- AMD/Intel GPU metrics; streaming responses with mid-stream failover.
- Update review screen with diff preview; OS-level sandbox for test execution.

## 0.24.0 delivered

- [x] Vertical monitoring sidebar.
- [x] Human-approved self-development with diff review, backup, verification and rollback.
