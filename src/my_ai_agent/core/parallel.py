"""Run independent read-only sub-tasks in parallel, one bounded agent loop each.

Workers get only the read tools and no approval handler, so they cannot change anything.
A failed worker is reported on its own; the others keep their results and are not re-run.
"""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

DELEGATE_TOOL = "delegate_tasks"
READ_ONLY_TOOLS = frozenset({
    "list_files", "read_file", "read_file_range", "read_image", "read_document",
    "code_outline", "repo_map", "git_inspect",
    "web_search", "fetch_url", "browse_page", "mcp_list_servers", "list_automations",
    "read_background_task",
    "glob_files", "grep_files", "search_files", "file_info",
})
MAX_TASKS, MAX_PARALLEL = 4, 3
RESULT_BUDGET = 3_000  # the combined report must fit the tool-output history limit

DELEGATE_SCHEMA = {"type": "function", "function": {
    "name": DELEGATE_TOOL,
    "description": (
        "Run 2-4 INDEPENDENT read-only file investigations in parallel. Workers can only read workspace "
        "files and see nothing of this conversation, so each task must be self-contained. Costs extra tokens."),
    "parameters": {"type": "object", "properties": {
        "tasks": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": MAX_TASKS}},
        "required": ["tasks"], "additionalProperties": False},
}}


def run_workers(tasks: Any, run_one: Callable[[str], str]) -> tuple[bool, str]:
    """Return (any_succeeded, combined report)."""
    if not (isinstance(tasks, list) and 2 <= len(tasks) <= MAX_TASKS
            and all(isinstance(t, str) and t.strip() for t in tasks)):
        return False, f"delegate_tasks needs 2 to {MAX_TASKS} non-empty task strings. Nothing was run."
    share = RESULT_BUDGET // len(tasks)

    def safe(task: str) -> tuple[bool, str]:
        try:
            return True, run_one(f"{task}\n\nAnswer concisely (under {share} characters).")
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        results = list(pool.map(safe, tasks))
    report = "\n\n".join(
        f"### Worker {number} ({'ok' if ok else 'FAILED'}): {task[:80]}\n{text[:share]}"
        for number, (task, (ok, text)) in enumerate(zip(tasks, results), 1))
    return any(ok for ok, _ in results), report
