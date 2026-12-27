"""Headless browser tool using already-installed Chrome or Edge (zero extra browser download)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.process_env import sanitized_environment
from my_ai_agent.core.security.workspace import Workspace, WorkspaceViolation
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.desktop_tools import wrap_untrusted_data
from my_ai_agent.core.tools.web_tools import _html_to_text, validate_public_http_url


def find_installed_browser() -> Path | None:
    """Locate an already-installed Chrome or Microsoft Edge binary on Windows."""
    candidates = [
        Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for path in candidates:
        if str(path) and path.is_file():
            return path
    return None


class BrowsePageTool:
    """Render JS-heavy web pages or capture page screenshots using installed Chrome/Edge."""

    def __init__(self, workspace: Workspace, browser_fn=None) -> None:
        self.workspace = workspace
        self._browser_fn = browser_fn or find_installed_browser

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "browse_page",
            "Render a public http(s) web page with headless Chrome/Edge (action='inspect' for JS-rendered text, or 'screenshot' to save PNG in workspace).",
            ActionRisk.READ,
        )

    def effective_risk(self, arguments: dict[str, Any]) -> ActionRisk:
        action = str(arguments.get("action", "inspect")).strip().casefold()
        return ActionRisk.WRITE if action == "screenshot" else ActionRisk.READ

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        url = str(arguments.get("url", "")).strip()
        action = str(arguments.get("action", "inspect")).strip().casefold() or "inspect"
        if action not in {"inspect", "screenshot"}:
            return ToolResult(False, "action must be 'inspect' or 'screenshot'.")
        try:
            validate_public_http_url(url)
        except ValueError as exc:
            return ToolResult(False, str(exc))

        browser = self._browser_fn()
        if browser is None:
            return ToolResult(False, "No installed Chrome or Microsoft Edge binary was found.")

        if action == "screenshot":
            rel = str(arguments.get("output_path", "page_screenshot.png")).strip() or "page_screenshot.png"
            try:
                out_path = self.workspace.resolve(rel, write=True)
            except WorkspaceViolation as exc:
                return ToolResult(False, str(exc))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                str(browser), "--headless=new", "--disable-gpu", "--no-sandbox",
                "--window-size=1280,800", f"--screenshot={out_path}", url,
            ]
            try:
                proc = subprocess.run(cmd, env=sanitized_environment(), capture_output=True, text=True, timeout=30)
            except Exception as exc:
                return ToolResult(False, f"Browser screenshot failed: {type(exc).__name__}: {exc}")
            if not out_path.is_file():
                return ToolResult(False, f"Screenshot was not created (exit={proc.returncode}).")
            return ToolResult(True, f"Rendered page screenshot saved to {rel}. Use read_image to inspect it.",
                              {"url": url, "path": rel})

        cmd = [str(browser), "--headless=new", "--disable-gpu", "--no-sandbox", "--dump-dom", url]
        try:
            proc = subprocess.run(
                cmd, env=sanitized_environment(), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
            )
        except Exception as exc:
            return ToolResult(False, f"Browser inspect failed: {type(exc).__name__}: {exc}")
        text = _html_to_text(proc.stdout or "")
        if not text:
            return ToolResult(False, f"Browser returned empty page content (exit={proc.returncode}).")
        if len(text) > 15_000:
            text = text[:15_000] + "\n\n… [truncated at 15000 chars]"
        return ToolResult(True, wrap_untrusted_data(f"browser:{url}", text), {"url": url, "chars": len(text)})
