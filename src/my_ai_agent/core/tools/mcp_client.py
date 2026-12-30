"""Pure-Python MCP (Model Context Protocol) stdio JSON-RPC 2.0 client and tools."""
from __future__ import annotations

import json
import os
import subprocess
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.security.process_env import sanitized_environment
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.desktop_tools import wrap_untrusted_data

DEFAULT_MCP_TIMEOUT = 20.0


@dataclass(slots=True)
class McpServerConfig:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "command": self.command, "args": list(self.args), "enabled": self.enabled}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "McpServerConfig | None":
        name = str(data.get("name", "")).strip()
        command = str(data.get("command", "")).strip()
        if not name or not command:
            return None
        args = [str(a) for a in (data.get("args") or [])]
        return cls(name=name, command=command, args=args, enabled=bool(data.get("enabled", True)))


class McpClientError(RuntimeError):
    """Raised when an MCP server fails to start, handshake, or respond."""


class McpStdioClient:
    """Line-delimited JSON-RPC 2.0 client over an MCP server's stdin/stdout."""

    def __init__(self, config: McpServerConfig, timeout: float = DEFAULT_MCP_TIMEOUT) -> None:
        self.config = config
        self.timeout = timeout
        self._proc: subprocess.Popen[str] | None = None
        self._req_id = 0
        self._lock = threading.Lock()
        self._initialized = False
        self._stderr_tail: deque[str] = deque(maxlen=40)

    def _kill_proc(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None
        self._initialized = False

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._initialized = False
        self._stderr_tail.clear()
        self._proc = subprocess.Popen(
            [self.config.command, *self.config.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=sanitized_environment(),
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        proc = self._proc

        def _drain_stderr() -> None:
            try:
                if proc.stderr is not None:
                    for line in proc.stderr:
                        self._stderr_tail.append(line.rstrip("\r\n"))
            except Exception:
                pass

        threading.Thread(target=_drain_stderr, daemon=True).start()
        self._initialize()

    def _send_raw(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise McpClientError("MCP process stdin is closed.")
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _read_response(self, expected_id: int) -> dict[str, Any]:
        if self._proc is None or self._proc.stdout is None:
            raise McpClientError("MCP process stdout is closed.")
        box: dict[str, Any] = {}

        def reader() -> None:
            assert self._proc is not None and self._proc.stdout is not None
            for line in self._proc.stdout:
                text = line.strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == expected_id:
                    box["msg"] = msg
                    return

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        t.join(self.timeout)
        if "msg" not in box:
            err_hint = f" (stderr: {self._stderr_tail[-1][:160]})" if self._stderr_tail else ""
            self._kill_proc()
            raise McpClientError(f"MCP server '{self.config.name}' timed out waiting for response #{expected_id}{err_hint}.")
        msg = box["msg"]
        if "error" in msg and msg["error"] is not None:
            raise McpClientError(f"MCP error: {msg['error']}")
        return msg.get("result") or {}

    def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._req_id += 1
        rid = self._req_id
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        self._send_raw(payload)
        return self._read_response(rid)

    def _initialize(self) -> None:
        if self._initialized:
            return
        self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "DeskPilot", "version": "0.34.1"},
        })
        self._send_raw({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    def list_tools(self) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_started()
            res = self._request("tools/list", {})
            tools = res.get("tools", [])
            return [t for t in tools if isinstance(t, dict)]

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> str:
        with self._lock:
            self._ensure_started()
            res = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}})
            content = res.get("content", [])
            if isinstance(content, list):
                parts = [str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content]
                return "\n".join(parts).strip() or json.dumps(res, ensure_ascii=False)
            return str(content or res)

    def close(self) -> None:
        with self._lock:
            self._kill_proc()


class McpManager:
    """Registry and lifecycle manager for configured MCP stdio servers."""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path
        self._servers: dict[str, McpServerConfig] = {}
        self._clients: dict[str, McpStdioClient] = {}
        self._lock = threading.RLock()
        if config_path is not None:
            self.load()

    def load(self) -> None:
        if self.config_path is None or not self.config_path.is_file():
            return
        try:
            items = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict):
                    cfg = McpServerConfig.from_dict(entry)
                    if cfg is not None:
                        self._servers[cfg.name] = cfg

    def save(self) -> None:
        if self.config_path is None:
            return
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        data = [cfg.to_dict() for cfg in self._servers.values()]
        self.config_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def register(self, cfg: McpServerConfig) -> None:
        self._servers[cfg.name] = cfg
        if cfg.name in self._clients:
            self._clients.pop(cfg.name).close()
        self.save()

    def remove(self, name: str) -> None:
        self._servers.pop(name, None)
        if name in self._clients:
            self._clients.pop(name).close()
        self.save()

    def servers(self) -> list[McpServerConfig]:
        return list(self._servers.values())

    def client(self, name: str) -> McpStdioClient:
        with self._lock:
            cfg = self._servers.get(name)
            if cfg is None or not cfg.enabled:
                raise McpClientError(f"MCP server '{name}' is not configured or disabled.")
            if name not in self._clients:
                self._clients[name] = McpStdioClient(cfg)
            return self._clients[name]

    def close_all(self) -> None:
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            client.close()


class McpListServersTool:
    def __init__(self, manager: McpManager) -> None:
        self.manager = manager

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "mcp_list_servers",
            "List configured MCP servers and optionally inspect available tools on a named server.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        server = str(arguments.get("server", "")).strip()
        if server:
            try:
                tools = self.manager.client(server).list_tools()
            except Exception as exc:
                return ToolResult(False, f"MCP list_tools failed for '{server}': {exc}")
            lines = [f"- {t.get('name', '?')}: {str(t.get('description', ''))[:120]}" for t in tools]
            return ToolResult(True, f"MCP tools on '{server}' ({len(tools)}):\n" + ("\n".join(lines) or "(none)"),
                              {"server": server, "count": len(tools)})
        servers = self.manager.servers()
        if not servers:
            return ToolResult(True, "هیچ سرور MCP پیکربندی نشده است (در تنظیمات می‌توانید اضافه کنید).", {"count": 0})
        lines = [f"- {s.name} ({'enabled' if s.enabled else 'disabled'}): {s.command} {' '.join(s.args)}" for s in servers]
        return ToolResult(True, "Configured MCP servers:\n" + "\n".join(lines), {"count": len(servers)})


class McpCallTool:
    def __init__(self, manager: McpManager) -> None:
        self.manager = manager

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "mcp_call_tool",
            "Call a tool exposed by a configured MCP server. Requires user approval.",
            ActionRisk.EXECUTE,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        server = str(arguments.get("server", "")).strip()
        tool = str(arguments.get("tool", "")).strip()
        args = arguments.get("arguments") or {}
        if not server or not tool:
            return ToolResult(False, "Both 'server' and 'tool' are required.")
        if not isinstance(args, dict):
            return ToolResult(False, "'arguments' must be an object.")
        try:
            out = self.manager.client(server).call_tool(tool, args)
        except Exception as exc:
            return ToolResult(False, f"MCP call failed ({server}.{tool}): {exc}")
        return ToolResult(True, wrap_untrusted_data(f"mcp:{server}.{tool}", out), {"server": server, "tool": tool})
