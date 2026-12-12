"""Armazenamento em disco (JSON, permissão 600). Guarda sessões: trate como segredo."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional


class Store:
    def __init__(self, home) -> None:
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.home, 0o700)
        except OSError:
            pass

    def path(self, name: str) -> Path:
        return self.home / name

    def read(self, name: str, default: Optional[Any] = None) -> Any:
        p = self.path(name)
        if not p.exists():
            return default
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def write(self, name: str, data: Any) -> None:
        p = self.path(name)
        tmp = p.with_suffix(p.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, p)

    def delete(self, name: str) -> None:
        try:
            self.path(name).unlink()
        except FileNotFoundError:
            pass
