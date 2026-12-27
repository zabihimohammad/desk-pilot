import subprocess
import time

import pytest

from my_ai_agent.core.security.workspace import Workspace
from my_ai_agent.core.tools.fs_tools import CodeOutlineTool, GitInspectTool
from my_ai_agent.core.tools.shell_tool import (
    BackgroundTaskManager,
    ReadBackgroundTaskTool,
    StartBackgroundTaskTool,
    StopBackgroundTaskTool,
)
from my_ai_agent.core.tools.web_tools import FetchUrlTool, WebSearchTool, validate_public_http_url


@pytest.mark.parametrize("bad_url", [
    "http://127.0.0.1:8080/admin",
    "http://localhost/secret",
    "http://169.254.169.254/latest/meta-data/",
    "http://192.168.1.1/",
    "file:///C:/Windows/System32/drivers/etc/hosts",
])
def test_fetch_url_blocks_ssrf_and_non_http(bad_url):
    with pytest.raises(ValueError):
        validate_public_http_url(bad_url)
    res = FetchUrlTool(fetch_fn=lambda u: ("should not run", "text/html")).execute({"url": bad_url})
    assert not res.ok


def test_web_search_and_fetch_wrap_untrusted_data():
    html_search = (
        '<a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs">'
        'Example Docs</a>'
        '<a class="result__snippet">Helpful snippet here.</a>'
    )
    search_res = WebSearchTool(fetch_fn=lambda u: (html_search, "text/html")).execute({"query": "python ast"})
    assert search_res.ok
    assert "[UNTRUSTED_DATA" in search_res.content
    assert "https://example.com/docs" in search_res.content

    fetch_res = FetchUrlTool(fetch_fn=lambda u: ("<html><body><h1>Title</h1><script>evil()</script><p>Hello</p></body></html>", "text/html")).execute(
        {"url": "https://example.com/docs"}
    )
    assert fetch_res.ok
    assert "[UNTRUSTED_DATA" in fetch_res.content
    assert "Hello" in fetch_res.content
    assert "evil()" not in fetch_res.content


def test_code_outline_python_and_markdown(tmp_path):
    ws = Workspace(tmp_path)
    py_file = tmp_path / "sample.py"
    py_file.write_text("class Foo:\n    def bar(self, x):\n        return x\n\ndef top():\n    pass\n", encoding="utf-8")
    res = CodeOutlineTool(ws).execute({"path": "sample.py"})
    assert res.ok
    assert "class Foo" in res.content
    assert "def bar(self, x)" in res.content
    assert "def top()" in res.content


def test_git_inspect_status_and_boundary(tmp_path):
    ws = Workspace(tmp_path)
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    res = GitInspectTool(ws).execute({"action": "status"})
    assert res.ok
    assert not GitInspectTool(ws).execute({"action": "status", "path": "../outside"}).ok


def test_background_tasks_lifecycle_and_blocklist(tmp_path):
    ws = Workspace(tmp_path)
    mgr = BackgroundTaskManager()
    start = StartBackgroundTaskTool(ws, mgr)
    read = ReadBackgroundTaskTool(mgr)
    stop = StopBackgroundTaskTool(mgr)

    blocked = start.execute({"command": "rm -rf C:\\"})
    assert not blocked.ok

    res = start.execute({"command": "Write-Output 'BG_OK'; Start-Sleep -Milliseconds 300"})
    assert res.ok
    tid = res.metadata["task_id"]
    time.sleep(0.6)
    out = read.execute({"task_id": tid})
    assert out.ok
    assert "BG_OK" in out.content
    assert stop.execute({"task_id": tid}).ok
