"""Ponte entre o Runner (thread) e quem mostra o estado (bot do Discord, etc.).

O Runner chama `reporter.update(...)` (estado atual) e `reporter.event(...)` (linha do histórico).
Nada aqui guarda senha, código ou token: só o que aparece nos painéis.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional

# níveis -> usados para cor/emoji no Discord
INFO, OK, WARN, ERROR = "info", "ok", "warn", "error"


@dataclass
class Event:
    level: str
    title: str
    text: str = ""
    at_ns: int = field(default_factory=time.time_ns)


class Reporter:
    """Thread-safe. `NullReporter` (sem hooks) é essa mesma classe sem ninguém consumindo."""

    def __init__(self, store=None, keep: int = 200) -> None:
        self._lock = threading.Lock()
        self._store = store
        self._events: Deque[Event] = deque(maxlen=keep)
        self._pending: List[Event] = []
        self._dirty = threading.Event()
        self.state: Dict[str, Any] = (store.read("status.json", {}) if store else {}) or {}
        self.state.setdefault("attempts_total", 0)
        self.state.setdefault("attempts_by_day", {})

    # ---- estado
    def update(self, **fields: Any) -> None:
        with self._lock:
            self.state.update(fields)
            self._persist()
        self._dirty.set()

    def bump_attempt(self, day: str) -> int:
        with self._lock:
            self.state["attempts_total"] = int(self.state.get("attempts_total", 0)) + 1
            days = self.state.setdefault("attempts_by_day", {})
            days[day] = int(days.get(day, 0)) + 1
            for old in sorted(days)[:-14]:  # guarda só as últimas duas semanas
                days.pop(old, None)
            self._persist()
            self._dirty.set()
            return days[day]

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def _persist(self) -> None:
        if self._store:
            try:
                self._store.write("status.json", self.state)
            except OSError:
                pass

    # ---- eventos
    def event(self, level: str, title: str, text: str = "") -> None:
        ev = Event(level, title, text)
        with self._lock:
            self._events.append(ev)
            self._pending.append(ev)
        self._dirty.set()

    def drain_events(self) -> List[Event]:
        with self._lock:
            out, self._pending = self._pending, []
            return out

    def recent(self, n: int = 10) -> List[Event]:
        with self._lock:
            return list(self._events)[-n:]

    def consume_dirty(self) -> bool:
        was = self._dirty.is_set()
        self._dirty.clear()
        return was
