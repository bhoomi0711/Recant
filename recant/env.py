"""Reads keys from a local .env file. On the host they are ordinary environment variables."""

from __future__ import annotations

import os
from pathlib import Path


def load(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        name, sign, value = line.partition("=")
        if sign and not name.lstrip().startswith("#") and value.strip():
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))
