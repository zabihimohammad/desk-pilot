from __future__ import annotations

import difflib
import urllib.parse
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from my_ai_agent.core.application.event_bus import EventBus
from my_ai_agent.core.application.models import AppEvent
from my_ai_agent.core.security.permissions import (
    ActionRisk, PermissionDecision, PermissionPolicy, PermissionRequest, RISK_EXPLANATIONS_FA,
)
from my_ai_agent.core.security.workspace import FolderAccessMode, Workspace, WorkspaceViolation
from my_ai_agent.core.tools.base import ToolResult
from my_ai_agent.core.tools.registry import ToolRegistry
from my_ai_agent.core.tools.shell_tool import rememberable_pattern


class ApprovalScope(StrEnum):
    ONCE = "once"                        # فقط این‌بار
    SESSION = "session"                  # این نشست
    COMMAND_PATTERN = "command_pattern"  # این الگوی دستور


@dataclass(frozen=True, slots=True)
class PendingApproval:
    approval_id: str
    tool_name: str
    arguments: dict[str, Any]
    target: str
    explanation: str
    risk: str = ""
    risk_explanation: str = ""
    diff: str = ""
    command_pattern: str = ""
    grant_folder: str = ""
    grant_write: bool = False
    enable_open_target: bool = False


@dataclass(frozen=True, slots=True)
class ToolExecution:
    status: str
    result: ToolResult | None = None
    approval: PendingApproval | None = None


# Tools that may be pre-approved for one self-development session. They only edit a *staged copy* under
# Workspace/.agent_updates, never the running installation; applying still needs the user's explicit review.
SESSION_APPROVABLE = frozenset({"replace_in_upgrade_file", "write_upgrade_file"})


class ToolExecutionService:
    """Runs registered tools; risky operations require explicit approval with optional session/pattern scopes."""

    def __init__(self, tools: ToolRegistry, policy: PermissionPolicy, events: EventBus, *, sandbox_root: Path | None = None) -> None:
        self.tools, self.policy, self.events = tools, policy, events
        self._sandbox_root = Path(sandbox_root).resolve() if sandbox_root else None
        self._pending: dict[str, PendingApproval] = {}
        self._session_grants: set[str] = set()
        self._user_session_tools: set[str] = set()
        self._user_command_patterns: set[str] = set()
        self._lock = RLock()

    def set_sandbox_root(self, path: Path | None) -> None:
        with self._lock:
            self._sandbox_root = Path(path).resolve() if path else None

    def grant_session(self, names: set[str] | frozenset[str]) -> None:
        """Skip the approval prompt for staged-edit tools until :meth:`clear_session_grants` (audited)."""
        allowed = set(names) & SESSION_APPROVABLE
        with self._lock:
            self._session_grants |= allowed
        self.events.publish(AppEvent("tool.session_grant", payload={"tools": sorted(allowed)}))

    def clear_session_grants(self) -> None:
        with self._lock:
            self._session_grants.clear()

    def clear_user_session_approvals(self) -> None:
        with self._lock:
            self._user_session_tools.clear()
            self._user_command_patterns.clear()

    def _is_in_sandbox(self, tool: Any, arguments: dict[str, Any]) -> bool:
        with self._lock:
            sandbox = self._sandbox_root
        if sandbox is None:
            return False
        workspace = getattr(tool, "workspace", None)
        if workspace is None:
            return False
        inside = False
        for key in ("path", "source", "destination", "cwd"):
            val = arguments.get(key)
            if val not in (None, ""):
                try:
                    resolved = workspace.resolve(str(val))
                    resolved.relative_to(sandbox)
                    inside = True
                except Exception:
                    return False
        if inside:
            return True
        # Default cwd="." for run_command
        if tool.spec.name == "run_command":
            try:
                workspace.root.relative_to(sandbox)
                return True
            except ValueError:
                return False
        return False

    @staticmethod
    def _preview_diff(tool: Any, arguments: dict[str, Any]) -> str:
        preview_fn = getattr(tool, "preview_diff", None)
        if callable(preview_fn):
            try:
                return str(preview_fn(arguments) or "")[:30000]
            except Exception:
                return ""
        if tool.spec.name == "write_file":
            workspace = getattr(tool, "workspace", None)
            rel = str(arguments.get("path", "")).strip()
            new_text = arguments.get("content")
            if workspace is not None and rel and isinstance(new_text, str):
                try:
                    path = workspace.resolve(rel, write=True)
                    old_lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
                    new_lines = new_text.splitlines(keepends=True)
                    return "".join(difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}"))[:30000]
                except Exception:
                    return ""
        return ""

    @staticmethod
    def _resolve_grant_folder(workspace: Workspace, raw_path: str, *, write: bool) -> str | None:
        raw = Path(raw_path).expanduser()
        if ".." in raw.parts or not raw.is_absolute():
            return None
        resolved = raw.resolve(strict=False)
        lowered_parts = {p.casefold() for p in resolved.parts}
        forbidden_parts = Workspace.PROTECTED_NAMES | {
            ".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube",
            "myaiagent", "windows", "system32", "syswow64",
        }
        if lowered_parts & forbidden_parts:
            return None
        lowered_seq = [p.casefold() for p in resolved.parts]
        if any(p in {"program files", "program files (x86)", "programdata", "user data"} for p in lowered_seq):
            return None
        if "appdata" in lowered_seq and "roaming" in lowered_seq:
            return None
        matched = workspace._match_folder(resolved)
        if matched is not None:
            folder, _ = matched
            if write and folder.mode == FolderAccessMode.READ_ONLY:
                return str(folder.path)
            return None
        cur = resolved if resolved.is_dir() else resolved.parent
        while not cur.exists() and cur != cur.parent:
            cur = cur.parent
        if not cur.is_dir() or cur == cur.parent:
            return None
        return str(cur)

    def request(self, name: str, arguments: dict[str, Any]) -> ToolExecution:
        tool = self.tools.get(name)
        target = self._describe_target(arguments)
        # Hard-blocked commands/actions are rejected immediately before any approval prompt.
        block_fn = getattr(tool, "is_blocked", None)
        if callable(block_fn):
            blocked_reason = block_fn(arguments)
            if blocked_reason:
                self.events.publish(AppEvent("tool.blocked", payload={"tool": name, "target": target, "reason": blocked_reason}))
                return ToolExecution("denied", result=ToolResult(False, blocked_reason, {"blocked": True}))

        risk_fn = getattr(tool, "effective_risk", None)
        effective_risk: ActionRisk = risk_fn(arguments) if callable(risk_fn) else tool.spec.risk

        # Validate workspace paths; if outside/read-only (and safe), ask user for folder access right here.
        workspace = getattr(tool, "workspace", None)
        grant_folder = ""
        grant_write = False
        if workspace is not None:
            is_write_tool = effective_risk in {ActionRisk.WRITE, ActionRisk.DESTRUCTIVE}
            checks: list[tuple[str, bool]] = []
            for key in ("path", "output_path"):
                if arguments.get(key) not in (None, ""):
                    checks.append((str(arguments[key]), is_write_tool))
            if arguments.get("cwd") not in (None, ""):
                checks.append((str(arguments["cwd"]), False))
            if arguments.get("destination") not in (None, ""):
                checks.append((str(arguments["destination"]), True))
            if arguments.get("source") not in (None, ""):
                op = str(arguments.get("operation", "")).lower()
                checks.append((str(arguments["source"]), op in {"move", "rename"}))
            if name == "open_target" and arguments.get("target") not in (None, ""):
                raw_target = str(arguments["target"]).strip()
                parsed_target = urllib.parse.urlparse(raw_target)
                if not (parsed_target.scheme.lower() in {"http", "https"} and parsed_target.netloc) and not (
                    parsed_target.scheme and len(parsed_target.scheme) > 1
                ):
                    checks.append((raw_target, False))
            for raw_p, needs_write in checks:
                try:
                    workspace.resolve(raw_p, write=needs_write)
                except WorkspaceViolation:
                    candidate_dir = self._resolve_grant_folder(workspace, raw_p, write=needs_write)
                    if candidate_dir is None:
                        raise
                    grant_folder = candidate_dir
                    grant_write = grant_write or needs_write

        enable_open_target = (
            name == "open_target"
            and getattr(tool, "state", None) is not None
            and not tool.state.is_enabled()
        )
        cmd_pattern = rememberable_pattern(str(arguments.get("command", ""))) if name == "run_command" else ""

        if grant_folder:
            mode_fa = "نوشتن و ذخیره" if grant_write else "خواندن"
            approval_risk = effective_risk if effective_risk in {ActionRisk.EXECUTE, ActionRisk.DESTRUCTIVE} else (
                ActionRisk.WRITE if grant_write else ActionRisk.READ
            )
            approval = PendingApproval(
                str(uuid4()),
                name,
                dict(arguments),
                f"{target} (مجوز {mode_fa} در {grant_folder})",
                f"این عملیات برای دسترسی به مسیر خارج از Workspace نیاز به مجوز {mode_fa} در پوشه زیر دارد:\n{grant_folder}",
                risk=approval_risk.value,
                risk_explanation=RISK_EXPLANATIONS_FA.get(approval_risk, ""),
                diff=self._preview_diff(tool, arguments),
                command_pattern=cmd_pattern,
                grant_folder=grant_folder,
                grant_write=grant_write,
                enable_open_target=enable_open_target,
            )
            with self._lock:
                self._pending[approval.approval_id] = approval
            self.events.publish(AppEvent("tool.approval_requested", payload={"approval_id": approval.approval_id, "tool": name, "target": approval.target, "risk": approval.risk}))
            return ToolExecution("awaiting_approval", approval=approval)

        in_sandbox = self._is_in_sandbox(tool, arguments)
        decision = self.policy.evaluate(
            PermissionRequest(name, effective_risk, target, tool.spec.description, in_sandbox=in_sandbox)
        )
        with self._lock:
            granted = name in self._session_grants
            user_session_ok = name != "run_command" and name in self._user_session_tools
            pattern_ok = bool(cmd_pattern and cmd_pattern in self._user_command_patterns)

        if decision.requires_approval and granted and name in SESSION_APPROVABLE:
            self.events.publish(AppEvent("tool.auto_approved", payload={"tool": name, "target": target, "reason": "self-development session, staged copy only"}))
            decision = PermissionDecision(True, False, "pre-approved for this self-development session")
        elif decision.requires_approval and (user_session_ok or pattern_ok):
            scope_reason = f"pattern:{cmd_pattern}" if pattern_ok else "user_session"
            self.events.publish(AppEvent("tool.auto_approved", payload={"tool": name, "target": target, "reason": scope_reason}))
            decision = PermissionDecision(True, False, f"pre-approved ({scope_reason})")

        if decision.requires_approval:
            approval = PendingApproval(
                str(uuid4()),
                name,
                dict(arguments),
                target,
                tool.spec.description,
                risk=effective_risk.value,
                risk_explanation=RISK_EXPLANATIONS_FA.get(effective_risk, ""),
                diff=self._preview_diff(tool, arguments),
                command_pattern=cmd_pattern,
                enable_open_target=enable_open_target,
            )
            with self._lock:
                self._pending[approval.approval_id] = approval
            self.events.publish(AppEvent("tool.approval_requested", payload={"approval_id": approval.approval_id, "tool": name, "target": target, "risk": effective_risk.value}))
            return ToolExecution("awaiting_approval", approval=approval)
        if not decision.allowed:
            self.events.publish(AppEvent("tool.denied", payload={"tool": name, "target": target, "reason": decision.reason}))
            return ToolExecution("denied", result=ToolResult(False, decision.reason))
        self.events.publish(AppEvent("tool.execution_started", payload={"tool": name, "target": target, "risk": effective_risk.value}))
        try:
            result = tool.execute(arguments)
        except Exception as exc:
            self.events.publish(AppEvent("tool.execution_failed", payload={"tool": name, "target": target, "error_type": type(exc).__name__}))
            raise
        self.events.publish(AppEvent("tool.executed", payload={"tool": name, "target": target, "ok": result.ok}))
        return ToolExecution("completed", result=result)

    @staticmethod
    def _describe_target(arguments: dict[str, Any]) -> str:
        """A human-meaningful target for approval prompts and audit records."""
        for key in ("path", "output_path", "destination", "target", "url", "query", "application", "command", "server", "job_id", "task_id", "build_id", "action"):
            value = arguments.get(key)
            if value not in (None, ""):
                return str(value)[:300]
        return "workspace"

    def pending_approvals(self) -> list[PendingApproval]:
        """Return defensive copies of approvals awaiting an explicit user decision."""
        with self._lock:
            return [replace(item, arguments=deepcopy(item.arguments)) for item in tuple(self._pending.values())]

    def approve(self, approval_id: str, *, scope: ApprovalScope = ApprovalScope.ONCE) -> ToolExecution:
        with self._lock:
            approval = self._pending.pop(approval_id, None)
        if approval is None:
            return ToolExecution("denied", result=ToolResult(False, "Approval is missing, expired, or already used."))
        tool = self.tools.get(approval.tool_name)
        workspace = getattr(tool, "workspace", None)
        prev_folder_mode: FolderAccessMode | None = None
        had_folder = False
        if workspace is not None and approval.grant_folder:
            grant_path = Path(approval.grant_folder).resolve(strict=False)
            for existing in workspace.allowed_folders():
                if existing.path == grant_path:
                    had_folder = True
                    prev_folder_mode = existing.mode
                    break
            workspace.add_folder(
                grant_path,
                FolderAccessMode.READ_WRITE if approval.grant_write else FolderAccessMode.READ_ONLY,
            )
        else:
            # Revalidate at approval time: the filesystem may have changed since the request.
            is_write_tool = (
                (getattr(tool, "effective_risk", None) or (lambda _a: tool.spec.risk))(approval.arguments)
                in {ActionRisk.WRITE, ActionRisk.DESTRUCTIVE}
            )
            if workspace is not None and "path" in approval.arguments and approval.arguments["path"] not in (None, ""):
                workspace.resolve(str(approval.arguments["path"]), write=is_write_tool)
            if workspace is not None and "output_path" in approval.arguments and approval.arguments["output_path"] not in (None, ""):
                workspace.resolve(str(approval.arguments["output_path"]), write=is_write_tool)
            if workspace is not None and "destination" in approval.arguments and approval.arguments["destination"] not in (None, ""):
                workspace.resolve(str(approval.arguments["destination"]), write=True)
            if workspace is not None and approval.arguments.get("source") not in (None, ""):
                moving = str(approval.arguments.get("operation", "")).lower() in {"move", "rename"}
                workspace.resolve(str(approval.arguments["source"]), write=moving)

        risk_fn = getattr(tool, "effective_risk", None)
        effective_risk: ActionRisk = risk_fn(approval.arguments) if callable(risk_fn) else tool.spec.risk
        if not approval.grant_folder:
            decision = self.policy.evaluate(PermissionRequest(
                approval.tool_name, effective_risk, approval.target, tool.spec.description
            ))
            if not decision.requires_approval:
                self.events.publish(AppEvent("tool.approval_failed", payload={"approval_id": approval_id, "tool": approval.tool_name, "reason": "policy_changed"}))
                return ToolExecution("denied", result=ToolResult(False, "Approval policy changed; request the operation again."))

        if scope == ApprovalScope.SESSION and approval.tool_name != "run_command" and not approval.grant_folder:
            with self._lock:
                self._user_session_tools.add(approval.tool_name)
        elif scope == ApprovalScope.COMMAND_PATTERN and approval.command_pattern:
            with self._lock:
                self._user_command_patterns.add(approval.command_pattern)

        self.events.publish(AppEvent("tool.execution_started", payload={"tool": approval.tool_name, "target": approval.target, "risk": effective_risk.value, "approved": True, "scope": scope.value}))
        temp_desktop_enabled = False
        if approval.enable_open_target and getattr(tool, "state", None) is not None and not tool.state.is_enabled():
            tool.state.set_enabled(True)
            temp_desktop_enabled = True
        try:
            result = tool.execute(approval.arguments)
        except Exception as exc:
            self.events.publish(AppEvent("tool.execution_failed", payload={"tool": approval.tool_name, "target": approval.target, "error_type": type(exc).__name__, "approval_id": approval_id}))
            self.events.publish(AppEvent("tool.approval_resolved", payload={"approval_id": approval_id, "tool": approval.tool_name, "approved": True, "ok": False}))
            raise
        finally:
            if temp_desktop_enabled:
                tool.state.set_enabled(False)
            if workspace is not None and approval.grant_folder and scope == ApprovalScope.ONCE:
                if had_folder and prev_folder_mode is not None:
                    workspace.add_folder(approval.grant_folder, prev_folder_mode)
                elif not had_folder:
                    workspace.remove_folder(approval.grant_folder)
        self.events.publish(AppEvent("tool.approval_resolved", payload={"approval_id": approval_id, "tool": approval.tool_name, "approved": True, "ok": result.ok, "scope": scope.value}))
        self.events.publish(AppEvent("tool.executed", payload={"tool": approval.tool_name, "target": approval.target, "ok": result.ok}))
        return ToolExecution("completed", result=result)

    def reject(self, approval_id: str) -> bool:
        with self._lock:
            approval = self._pending.pop(approval_id, None)
        if approval is None:
            return False
        self.events.publish(AppEvent("tool.approval_resolved", payload={"approval_id": approval_id, "tool": approval.tool_name, "approved": False}))
        return True
