"""Test runs are recorded in the same agent.log as the app (set AGENT_LOG_DIR to redirect)."""
import logging
import os
from pathlib import Path

from my_ai_agent.infrastructure import trace
from my_ai_agent.infrastructure.logging_setup import configure_logging

configure_logging(Path(os.environ["AGENT_LOG_DIR"]) if os.environ.get("AGENT_LOG_DIR") else None)
trace.install()


def pytest_runtest_logreport(report):
    if report.when == "call" or report.outcome != "passed":
        trace.event("test", logging.ERROR if report.failed else logging.INFO, name=report.nodeid,
                    phase=report.when, outcome=report.outcome, seconds=round(report.duration, 2),
                    error=report.longreprtext if report.failed else "")
