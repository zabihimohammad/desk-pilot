from my_ai_agent.core.security.permissions import (
    ActionRisk, PermissionPolicy, PermissionRequest,
)


def test_read_action_is_allowed_without_approval() -> None:
    decision = PermissionPolicy().evaluate(
        PermissionRequest("read_file", ActionRisk.READ, "docs/readme.txt")
    )
    assert decision.allowed
    assert not decision.requires_approval


def test_write_action_requires_approval() -> None:
    decision = PermissionPolicy().evaluate(
        PermissionRequest("write_file", ActionRisk.WRITE, "docs/readme.txt")
    )
    assert not decision.allowed
    assert decision.requires_approval
