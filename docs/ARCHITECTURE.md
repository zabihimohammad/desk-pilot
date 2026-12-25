# Architecture Decision Record — Foundation

## Direction

Rebuild the domain/application core while retaining the current PySide6 GUI temporarily as a compatibility shell. The new UI will consume application services through signals/use-case interfaces; it will not call providers or execute tools directly.

## Dependency direction

`ui -> app -> core <- infrastructure`

- `core`: framework-independent contracts, policies, entities and interfaces.
- `app`: use cases and composition; coordinates core services.
- `infrastructure`: concrete provider APIs, persistence, OS/browser adapters.
- `ui`: PySide6 presentation only.

## Non-negotiable boundaries

1. Every filesystem tool receives a `Workspace`; no implicit `Path.cwd()` authority.
2. Resolve paths before access and reject traversal and symlink escapes.
3. Tool calls pass through `PermissionPolicy` and an approval workflow.
4. No arbitrary shell execution. Only fixed, argument-free commands run (see `RunWorkspaceCommandTool`), in isolated mode and with a sanitised environment.
5. Provider adapters normalize requests/responses but preserve provider-specific capability declarations.
6. Network calls and long-running tools must not block the Qt UI thread.
7. Store secrets outside source control; redact secrets from logs and exports.
8. Persist task state and tool audit events before enabling resumable autonomous workflows.

## Initial technology choices

- Python 3.11+
- PySide6 for desktop UI
- Pydantic for validated external/configuration payloads where needed
- SQLite for durable local state
- pytest for unit/integration/security tests
- Ruff and mypy for quality gates

## Deferred decisions

Vector database, browser automation engine, MCP transport, plugin packaging, and OS-level sandbox implementation are deferred until requirements and threat model are tested. Do not introduce them merely for architectural fashion.


## Application services (M1)

`app.bootstrap.build_services()` composes the workspace, permission policy, registries, event bus, task manager, conversation service, and SQLite store. Core use-cases do not import PySide6. The UI should subscribe to application events and dispatch commands through services; it must not mutate persistence directly.

The task manager validates state transitions. Terminal states cannot be reopened. The event bus is thread-safe for subscription/publication, but handlers execute synchronously; UI consumers should bridge events into Qt signals and avoid blocking handlers. SQLite uses WAL and stores conversations/messages plus an append-only event log.

## Desktop application (0.8.0)

`my_ai_agent.ui.desktop` is a PySide6 presentation layer. It delegates provider requests to a `QThread` worker and uses the application services for conversation persistence and task lifecycle tracking. The UI currently supports Groq Chat Completions and Gemini `generateContent`. Provider adapters use the standard library HTTP client, explicit request timeouts, and sanitized errors. API keys are stored through `keyring` in the Windows Credential Manager; the UI can import the Groq/Gemini values from a legacy `.env` file without copying that file into the project. Provider/model/workspace preferences use `QSettings`. The Windows installer installs runtime requirements directly from `requirements.txt` and does not require an editable build step. This preview intentionally exposes no OS-control or shell tool; those will be introduced through the permission-gated tool layer.


## Workspace tools and approvals (0.8.0)

The application bootstrap registers four explicit tools: `list_files`, `read_file`, `search_files`, and `write_file`. Each tool receives the same resolved `Workspace` boundary. Text reads and writes are UTF-8 and size-limited. Write operations are represented as one-time pending approvals and are not executed until the desktop user accepts the confirmation dialog. Approval requests, decisions, and execution results are appended to the SQLite event log. No shell or arbitrary Python execution is exposed in this release.

## Agent orchestration and provider tool calling (0.8.0)

`core.agent.AgentEngine` runs a bounded model/tool/result loop shared by Groq and Gemini. It supplies JSON schemas for registered Workspace tools and enforces a maximum iteration count. Groq uses Chat Completions function tools; Gemini translates the same internal schema to `functionDeclarations` and normalizes `functionCall` responses back into the shared contract. Gemini's raw function-call parts are retained in the conversation history so opaque thought signatures survive the next request. Consecutive Gemini function responses are grouped into one user turn.

Every model-proposed tool action still passes through `ToolExecutionService`. Read-only Workspace tools run automatically. Writes create a one-time approval request; the desktop worker pauses while the UI presents the exact tool, target, explanation, and a bounded argument preview. The filesystem boundary and permission decision are rechecked at approval time to reduce time-of-check/time-of-use risks. Denials and tool failures are returned to the model as tool results. The loop is bounded to eight iterations by default.

The desktop stop control is cooperative: it is checked between provider and tool steps. It does not forcibly terminate a blocking HTTP request. Tool calls and provider work execute in a worker thread, not the Qt UI thread. The current release does not execute shell commands or arbitrary Python and does not control other desktop applications.


## Durable conversations and task recovery (0.9.0)

Conversations and task records are stored in the workspace-local SQLite database. The desktop UI can enumerate saved conversations and reconstruct user/assistant context when one is selected. Task rows preserve provider/model metadata, status, result, and error details. On startup, non-terminal tasks are marked failed with an interruption explanation; no model call, tool operation, or pending approval is automatically replayed. The schema update is additive and leaves existing conversation/event rows intact.


## Provider-specific model catalogs (0.10.0)

The desktop UI keeps independent model catalogs per provider. Model discovery signals carry the provider identity, so a delayed response cannot overwrite another provider's picker. Gemini's API model list is filtered to current conversational model families; retired/legacy Gemini IDs and modality-only models are excluded. The live API catalog remains authoritative for the models enabled for a given key.


## Routing, telemetry and monitoring (0.23.0)

`core.routing` is framework-independent: `errors` classifies failures, `cooldown` tracks unavailable providers, `config` holds the user's priority list and `router.ProviderRouter` performs one model call with failover. `AgentEngine.run(..., router=..., recorder=...)` routes every generation step through it. Failover is confined to the model call, so tool execution (and therefore every side effect) is never repeated. `core.telemetry.RequestRecorder` collects timings/tokens for one request and `SQLiteStore.add_request_metrics` persists them.

`monitoring` contains Qt-free samplers (system, network, VPN heuristics, public IP) and `MonitorService`, which runs a fast and a slow daemon thread and publishes immutable `MonitorSnapshot` objects. The UI re-emits them through a Qt signal, so no probe can block the interface thread.

Dependency direction is unchanged: `ui -> app -> core <- infrastructure`; `core.routing` detects provider errors by attributes (duck typing) and never imports infrastructure.


## Self-development pipeline (0.24.0)

`core.tools.self_upgrade` (agent tools: prepare, write, replace, validate) only ever touches a staged copy under `Workspace/.agent_updates`. `core.upgrade.manager.UpgradeManager` is the human-gated half: it plans (hash-checked against what validation tested, allow-list, syntax check), applies atomically with a backup under `<install>/.update_backups`, verifies by importing the UI in a clean interpreter, and rolls back on any failure. It is not registered as a tool. `rollback.py` and `launch.py` are deliberately outside the replaceable set and use only the standard library, so they keep working even if an update breaks the application.


## Chat-driven self-development (0.25.0)

`core.selfdev` detects the intent and builds the model-facing instructions; `core.tools.app_source` gives the model read-only access to its own source (installed or staged); the window stages the build (`PrepareSelfUpgradeTool`), grants a session-scoped approval for staged edits only (`ToolExecutionService.grant_session`, hard-limited to `SESSION_APPROVABLE`), passes a `finish_gate` into `AgentEngine.run`, and after the run reports the ground truth from `UpgradeManager.progress`. The model's own claims are never used as the outcome.
