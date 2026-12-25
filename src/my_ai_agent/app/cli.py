from __future__ import annotations

import argparse
from pathlib import Path

from my_ai_agent.app.bootstrap import build_services


def main() -> None:
    parser = argparse.ArgumentParser(description="My AI Agent foundation diagnostics")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--database", type=Path, default=None)
    args = parser.parse_args()
    services = build_services(args.workspace, args.database)
    print("My AI Agent application services initialized.")
    print(f"Workspace: {services.workspace.root}")
    print(f"Conversations: {len(services.conversations.list())}")
    print(f"Tasks in memory: {len(services.tasks.list())}")
