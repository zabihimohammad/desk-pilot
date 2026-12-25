"""The whole self-upgrade life cycle on a throw-away project: stage -> edit -> validate -> review -> apply -> roll back."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import rollback as standalone_rollback
from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools import self_upgrade
from my_ai_agent.core.upgrade.manager import UpgradeManager, hash_tree, is_allowed, is_sensitive

PROJECT_FILES = {
    "pyproject.toml": '[project]\nname = "demo"\nversion = "1"\n[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    "README.md": "demo\n",
    "requirements.txt": "pydantic\n",
    "launch.py": "# launcher v1\n",
    "rollback.py": "# rollback v1\n",
    "src/my_ai_agent/__init__.py": '__version__ = "1.0.0"\n',
    "src/my_ai_agent/feature.py": "def greet():\n    return 'سلام'\n",
    "src/my_ai_agent/core/security/policy.py": "ALLOW = False\n",
    "tests/test_feature.py": "from my_ai_agent.feature import greet\n\ndef test_greet():\n    assert greet()\n",
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    project = tmp_path / "install"
    for rel, text in PROJECT_FILES.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(self_upgrade, "_project_root", lambda: project)
    ws = Workspace(workspace)
    manager = UpgradeManager(workspace, project, verifier=lambda root: (True, "ok"))
    return project, ws, manager


def stage(ws, goal="افزودن قابلیت"):
    result = self_upgrade.PrepareSelfUpgradeTool(ws).execute({"goal": goal})
    assert result.ok, result.content
    return result.metadata["build_id"]


def edit(ws, build_id, path, old, new):
    result = self_upgrade.ReplaceInUpgradeFileTool(ws).execute({"build_id": build_id, "path": path, "old_str": old, "new_str": new})
    assert result.ok, result.content


def validate(ws, build_id):
    result = self_upgrade.ValidateAndPackageUpgradeTool(ws).execute({"build_id": build_id})
    assert result.ok, result.content
    return result


def test_replace_tool_edits_exactly_once_and_reports_problems(env):
    project, ws, _ = env
    build = stage(ws)
    tool = self_upgrade.ReplaceInUpgradeFileTool(ws)
    ok = tool.execute({"build_id": build, "path": "src/my_ai_agent/feature.py", "old_str": "'سلام'", "new_str": "'درود'"})
    assert ok.ok
    staged = ws.resolve(f".agent_updates/builds/{build}/project/src/my_ai_agent/feature.py")
    assert "درود" in staged.read_text(encoding="utf-8")
    assert "سلام" in (project / "src/my_ai_agent/feature.py").read_text(encoding="utf-8")   # installation untouched
    assert not tool.execute({"build_id": build, "path": "src/my_ai_agent/feature.py", "old_str": "nope", "new_str": "x"}).ok
    assert not tool.execute({"build_id": build, "path": "src/my_ai_agent/feature.py", "old_str": "e", "new_str": "x"}).ok  # not unique
    assert not tool.execute({"build_id": "../../x", "path": "a.py", "old_str": "a", "new_str": "b"}).ok
    assert not tool.execute({"build_id": build, "path": "../escape.py", "old_str": "a", "new_str": "b"}).ok


def test_crlf_files_can_be_edited_with_lf_snippets(env):
    project, ws, _ = env
    (project / "src/my_ai_agent/feature.py").write_bytes(b"def greet():\r\n    return 1\r\n")
    build = stage(ws)
    edit(ws, build, "src/my_ai_agent/feature.py", "def greet():\n    return 1\n", "def greet():\n    return 2\n")
    staged = ws.resolve(f".agent_updates/builds/{build}/project/src/my_ai_agent/feature.py")
    assert staged.read_bytes() == b"def greet():\r\n    return 2\r\n"


def test_full_lifecycle_apply_then_rollback(env):
    project, ws, manager = env
    build = stage(ws, "تغییر سلام")
    edit(ws, build, "src/my_ai_agent/feature.py", "'سلام'", "'درود'")
    assert not manager.plan(build).can_apply                      # not validated yet
    validate(ws, build)

    plan = manager.plan(build)
    assert plan.can_apply and [c.path for c in plan.changes] == ["src/my_ai_agent/feature.py"]
    assert "-    return 'سلام'" in manager.unified_diff(build, "src/my_ai_agent/feature.py")
    before = hash_tree(project)

    result = manager.apply(build)
    assert result.ok and result.backup_id
    assert "درود" in (project / "src/my_ai_agent/feature.py").read_text(encoding="utf-8")
    assert manager.pending()["backup_id"] == result.backup_id
    assert manager.candidates()[0].status == "applied"
    assert not manager.plan(build).can_apply                      # cannot apply twice

    rolled = manager.rollback()
    assert rolled.ok and rolled.files == ["src/my_ai_agent/feature.py"]
    assert hash_tree(project) == before                           # byte-for-byte identical to before
    assert manager.pending() is None
    assert not manager.rollback().ok                              # nothing left to undo


def test_editing_after_validation_blocks_apply(env):
    _, ws, manager = env
    build = stage(ws)
    edit(ws, build, "src/my_ai_agent/feature.py", "'سلام'", "'درود'")
    validate(ws, build)
    edit(ws, build, "src/my_ai_agent/feature.py", "'درود'", "'unvalidated'")     # sneaks in after the tests ran
    plan = manager.plan(build)
    assert not plan.can_apply and "بعد از اعتبارسنجی" in " ".join(plan.problems)
    assert not manager.apply(build).ok


def test_failing_tests_never_become_applicable(env):
    _, ws, manager = env
    build = stage(ws)
    edit(ws, build, "src/my_ai_agent/feature.py", "return 'سلام'", "return ''")
    result = self_upgrade.ValidateAndPackageUpgradeTool(ws).execute({"build_id": build})
    assert not result.ok
    assert not manager.plan(build).can_apply


def test_protected_files_are_ignored_and_sensitive_ones_flagged(env):
    project, ws, manager = env
    build = stage(ws)
    staged = ws.resolve(f".agent_updates/builds/{build}/project")
    (staged / "launch.py").write_text("# hijacked launcher\n", encoding="utf-8")
    (staged / "rollback.py").write_text("# hijacked rollback\n", encoding="utf-8")
    (staged / "evil.bat").write_text("calc\n", encoding="utf-8")
    (staged / "src/my_ai_agent/core/security/policy.py").write_text("ALLOW = True\n", encoding="utf-8")
    (staged / "src/my_ai_agent/new_module.py").write_text("X = 1\n", encoding="utf-8")
    validate(ws, build)
    plan = manager.plan(build)
    assert sorted(plan.ignored) == ["evil.bat", "launch.py", "rollback.py"]
    kinds = {c.path: (c.kind, c.sensitive) for c in plan.changes}
    assert kinds["src/my_ai_agent/new_module.py"] == ("added", False)
    assert kinds["src/my_ai_agent/core/security/policy.py"] == ("modified", True) and plan.has_sensitive
    assert manager.apply(build).ok
    assert (project / "launch.py").read_text() == "# launcher v1\n" and not (project / "evil.bat").exists()
    assert manager.rollback().ok
    assert not (project / "src/my_ai_agent/new_module.py").exists()           # added file removed again
    assert "ALLOW = False" in (project / "src/my_ai_agent/core/security/policy.py").read_text()


def test_dependency_change_is_reported(env):
    _, ws, manager = env
    build = stage(ws)
    edit(ws, build, "requirements.txt", "pydantic", "pydantic\npsutil")
    validate(ws, build)
    assert manager.plan(build).needs_install
    assert "install_windows.bat" in manager.apply(build).message


def test_syntax_error_is_caught_before_anything_is_written(env):
    project, ws, manager = env
    build = stage(ws)
    staged = ws.resolve(f".agent_updates/builds/{build}/project/src/my_ai_agent/feature.py")
    staged.write_text("def broken(:\n", encoding="utf-8")
    manifest_path = staged.parents[3] / "upgrade.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update({"status": "validated", "tests_passed": None, "validated_hashes": hash_tree(staged.parents[2] / "project")})
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")        # simulate a tampered "validated" build
    before = hash_tree(project)
    plan = manager.plan(build)
    assert not plan.can_apply and any("خطای نحوی" in p for p in plan.problems)
    assert manager.apply(build).ok is False and hash_tree(project) == before


def test_failed_post_apply_check_rolls_back_automatically(env):
    project, ws, _ = env
    manager = UpgradeManager(ws.root, project, verifier=lambda root: (False, "ImportError: boom"))
    build = stage(ws)
    edit(ws, build, "src/my_ai_agent/feature.py", "'سلام'", "'درود'")
    validate(ws, build)
    before = hash_tree(project)
    result = manager.apply(build)
    assert not result.ok and "boom" in result.message
    assert hash_tree(project) == before and manager.pending() is None


def test_default_import_check_catches_a_broken_module(env):
    project, ws, _ = env
    # real verifier against a tree whose UI module cannot be imported
    (project / "src/my_ai_agent/ui").mkdir(parents=True)
    (project / "src/my_ai_agent/ui/desktop.py").write_text("raise RuntimeError('broken ui')\n")
    (project / "src/my_ai_agent/app").mkdir(parents=True)
    (project / "src/my_ai_agent/app/bootstrap.py").write_text("")
    from my_ai_agent.core.upgrade.manager import import_check
    ok, detail = import_check(project, timeout=60)
    assert not ok and "broken ui" in detail


def test_standalone_rollback_script_matches_manager(env):
    project, ws, manager = env
    build = stage(ws)
    edit(ws, build, "src/my_ai_agent/feature.py", "'سلام'", "'درود'")
    validate(ws, build)
    before = hash_tree(project)
    assert manager.apply(build).ok
    ok, message = standalone_rollback.rollback_latest(project)
    assert ok and hash_tree(project) == before and manager.pending() is None


def test_launcher_rolls_back_an_update_that_cannot_start(env, tmp_path):
    project, ws, manager = env
    shutil.copy(Path(standalone_rollback.__file__), project / "rollback.py")
    shutil.copy(Path(standalone_rollback.__file__).with_name("launch.py"), project / "launch.py")
    for pkg in ("my_ai_agent/infrastructure", "my_ai_agent/ui"):
        (project / "src" / pkg).mkdir(parents=True, exist_ok=True)
        (project / "src" / pkg / "__init__.py").write_text("")
    (project / "src/my_ai_agent/infrastructure/logging_setup.py").write_text("def configure_logging(d): pass\n")
    (project / "src/my_ai_agent/ui/desktop.py").write_text("def main():\n    return 0\n")
    build = stage(ws)
    edit(ws, build, "src/my_ai_agent/feature.py", "'سلام'", "'درود'")
    validate(ws, build)
    assert manager.apply(build).ok
    (project / "src/my_ai_agent/ui/desktop.py").write_text("raise RuntimeError('update broke startup')\n")   # simulate bad update
    # the fake "bad update" is not part of the backup; the launcher must still undo the recorded files
    # Prevent launch.py's tkinter error dialog from blocking headless Windows test runs.
    stub_dir = tmp_path / "tk_stub"
    stub_dir.mkdir()
    (stub_dir / "tkinter.py").write_text("class Tk:\n    def __init__(self): raise RuntimeError('headless')\n", encoding="utf-8")
    env_vars = {"LOCALAPPDATA": str(tmp_path / "local"), "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
                "MYAIAGENT_RELAUNCHED": "1", "PATH": "", "PYTHONPATH": str(stub_dir)}
    subprocess.run([sys.executable, str(project / "launch.py")], cwd=project, env=env_vars, timeout=60,
                   capture_output=True)
    log = (tmp_path / "local" / "MyAIAgent" / "logs" / "startup.log").read_text(encoding="utf-8")
    assert "AUTOMATIC ROLLBACK" in log and "update broke startup" in log
    assert "سلام" in (project / "src/my_ai_agent/feature.py").read_text(encoding="utf-8")
    assert manager.pending() is None


def test_path_policy_helpers():
    assert is_allowed("src/x.py") and is_allowed("docs/a.md") and is_allowed("requirements.txt")
    assert not is_allowed("launch.py") and not is_allowed("rollback.py") and not is_allowed("evil.bat")
    assert not is_allowed("") and not is_allowed("other/x.py")
    assert is_sensitive("src/my_ai_agent/core/upgrade/manager.py") and not is_sensitive("src/my_ai_agent/ui/desktop.py")
