"""Deterministic UTF-8 boundaries for local model subprocesses."""

from __future__ import annotations

import os
from collections.abc import Mapping


UTF8_ENCODING = "utf-8"


def utf8_subprocess_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a child environment that never falls back to a Windows code page."""

    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    if extra:
        environment.update({str(key): str(value) for key, value in extra.items()})
    return environment
