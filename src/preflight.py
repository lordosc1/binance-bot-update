from __future__ import annotations

import os
from typing import Protocol


class Logger(Protocol):
    def error(self, msg: str, *args: object) -> None: ...


def run_preflight(logger: Logger) -> bool:
    venv_python = os.path.join(".venv", "Scripts", "python.exe")
    if os.path.exists(venv_python):
        return True

    logger.error(
        "Missing venv Python at %s. Run VS Code task \"Create venv\" and ensure Python is installed and added to PATH.",
        venv_python,
    )
    return False
