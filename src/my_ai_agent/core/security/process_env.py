"""Environment hygiene for child processes started by agent tools."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping

_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)
_DANGEROUS_PREFIXES = ("PYTHON",)  # PYTHONPATH/PYTHONSTARTUP/PYTHONHOME... change interpreter behaviour


def sanitized_environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment without secrets or interpreter-altering variables.

    Code that an approved command executes (for example the project's tests) must not be able
    to read API keys that the desktop app inherited from the user's shell.
    """
    source = os.environ if base is None else base
    clean: dict[str, str] = {}
    for name, value in source.items():
        upper = name.upper()
        if _SECRET_NAME.search(upper) or upper.startswith(_DANGEROUS_PREFIXES):
            continue
        clean[name] = value
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    clean["GIT_TERMINAL_PROMPT"] = "0"
    clean["GIT_CONFIG_NOSYSTEM"] = "1"
    return clean
