from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ActionRisk(StrEnum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"
    DESTRUCTIVE = "destructive"
    NETWORK = "network"


class AutonomyLevel(StrEnum):
    """User-selectable autonomy modes; ASK_ALL is always the safe default."""

    ASK_ALL = "ask_all"              # بپرس برای همه‌چیز
    AUTO_EDIT = "auto_edit"          # ویرایش در پوشه‌های مجاز خودکار و اجرای دستور با تأیید
    SANDBOX_AUTO = "sandbox_auto"    # خودکار فقط در sandbox


RISK_EXPLANATIONS_FA: dict[ActionRisk, str] = {
    ActionRisk.READ: "عملیات فقط‌خواندنی است و تغییری روی فایل‌ها یا سیستم ایجاد نمی‌کند.",
    ActionRisk.WRITE: "این عملیات فایل یا پوشه‌ای را ایجاد، ویرایش یا جابه‌جا می‌کند.",
    ActionRisk.EXECUTE: "این عملیات یک دستور یا برنامه را با دسترسی کاربر روی سیستم اجرا می‌کند.",
    ActionRisk.DESTRUCTIVE: "این عملیات فایل یا پوشه‌ای را به سطل بازیافت منتقل می‌کند و ممکن است روی پروژه اثر بگذارد.",
    ActionRisk.NETWORK: "این عملیات درخواست شبکه‌ای به بیرون ارسال می‌کند.",
}


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    action: str
    risk: ActionRisk
    target: str
    explanation: str = ""
    in_sandbox: bool = False


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    allowed: bool
    requires_approval: bool
    reason: str


class PermissionPolicy:
    """Autonomy-aware permission policy. Defaults to conservative ASK_ALL."""

    _APPROVAL_RISKS = {ActionRisk.WRITE, ActionRisk.EXECUTE,
                       ActionRisk.DESTRUCTIVE, ActionRisk.NETWORK}
    _AUTO_EDIT_TOOLS = frozenset({
        "write_file", "patch_file", "create_directory", "save_skill",
        "write_upgrade_file", "replace_in_upgrade_file",
    })
    _SANDBOX_AUTO_TOOLS = _AUTO_EDIT_TOOLS | frozenset({"copy_move_rename"})

    def __init__(self, autonomy: AutonomyLevel = AutonomyLevel.ASK_ALL) -> None:
        self.autonomy = autonomy

    def set_autonomy(self, level: AutonomyLevel) -> None:
        self.autonomy = AutonomyLevel(level)

    def evaluate(self, request: PermissionRequest) -> PermissionDecision:
        if request.risk not in self._APPROVAL_RISKS:
            return PermissionDecision(
                allowed=True,
                requires_approval=False,
                reason="Read-only action permitted by default.",
            )
        if self.autonomy == AutonomyLevel.AUTO_EDIT:
            if request.risk == ActionRisk.WRITE and request.action in self._AUTO_EDIT_TOOLS:
                return PermissionDecision(
                    allowed=True,
                    requires_approval=False,
                    reason="Auto-approved file edit inside allowed folder (AUTO_EDIT autonomy).",
                )
        elif self.autonomy == AutonomyLevel.SANDBOX_AUTO:
            if request.in_sandbox and request.risk in {ActionRisk.WRITE, ActionRisk.EXECUTE} and request.action in self._SANDBOX_AUTO_TOOLS:
                return PermissionDecision(
                    allowed=True,
                    requires_approval=False,
                    reason="Auto-approved inside sandbox directory (SANDBOX_AUTO autonomy).",
                )
        return PermissionDecision(
            allowed=False,
            requires_approval=True,
            reason=f"User approval required for {request.risk.value} action.",
        )
