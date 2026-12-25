import time

import pytest

from my_ai_agent.core.agent import summarize_history_if_needed
from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation
from my_ai_agent.core.tools.shell_tool import RunCommandTool, is_readonly_command, rememberable_pattern


@pytest.mark.parametrize("command", ["cat ../secret", "type C:\\secret", "dir ..", "git branch -D main",
                                     "git diff --output=x"])
def test_not_auto_approved(command):
    assert not is_readonly_command(command)


def test_chains_and_interpreters_are_not_remembered():
    assert rememberable_pattern("echo a ; del x") == ""
    assert rememberable_pattern("python -c 1") == ""


def test_git_internals_not_writable(tmp_path):
    with pytest.raises(WorkspaceViolation):
        Workspace(tmp_path).resolve(".git/config", write=True)


def test_silent_command_times_out(tmp_path):
    started = time.monotonic()
    result = RunCommandTool(Workspace(tmp_path)).execute({"command": "sleep 8", "timeout": 1})
    assert not result.ok and time.monotonic() - started < 5


def test_summary_keeps_tool_pairs_and_current_request():
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "now"}]
    for i in range(12):
        history += [{"role": "assistant", "content": "", "tool_calls": [{"id": str(i)}]},
                    {"role": "tool", "content": "x" * 9000}, {"role": "tool", "content": "y" * 9000}]
    out = summarize_history_if_needed(history)
    assert out[1]["content"] == "now" and out[3]["role"] == "assistant"
