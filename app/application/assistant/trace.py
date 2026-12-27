"""What the assistant is doing right now, step by step.

Steps are sent to the page while they happen and stored with the answer.
Everything here is measured or quoted, nothing is staged.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

Emit = Callable[[dict[str, Any]], None]
STORED_THINKING = 2000


class Step:
    def __init__(self, trace: Trace, number: int, kind: str, label: str) -> None:
        self._trace = trace
        self.number, self.kind, self.label = number, kind, label
        self.status, self.note, self.thinking = "running", "", ""
        self.at = trace.elapsed()
        self.ms: int | None = None
        self.lines: list[dict[str, Any]] = []
        self._send()

    def dump(self) -> dict[str, Any]:
        return {
            "id": self.number,
            "kind": self.kind,  # read | think | tool
            "label": self.label,
            "status": self.status,  # running | done | error
            "note": self.note,
            "at": self.at,
            "ms": self.ms,
            "lines": list(self.lines),
            "thinking": self.thinking,
        }

    def _send(self) -> None:
        self._trace.emit({"type": "step", "step": self.dump()})

    def log(self, text: str) -> None:
        self.lines.append({"at": self._trace.elapsed(), "text": text})
        self._send()

    def think(self, piece: str) -> None:
        self.thinking += piece
        self._trace.emit({"type": "thinking", "id": self.number, "text": piece})

    def end(self, note: str = "", *, ok: bool = True) -> None:
        if self.ms is None:
            self.ms = self._trace.elapsed() - self.at
            self.status, self.note = "done" if ok else "error", note
            self._send()


class Trace:
    def __init__(self, emit: Emit | None = None) -> None:
        self.emit: Emit = emit or (lambda event: None)
        self._started = time.monotonic()
        self.steps: list[Step] = []

    def elapsed(self) -> int:
        """Milliseconds since the message arrived."""
        return int((time.monotonic() - self._started) * 1000)

    def step(self, kind: str, label: str) -> Step:
        step = Step(self, len(self.steps) + 1, kind, label)
        self.steps.append(step)
        return step

    def stop(self) -> None:
        """Whatever was still running when the turn broke off."""
        for step in self.steps:
            step.end("Dừng giữa chừng", ok=False)

    def dump(self) -> list[dict[str, Any]]:
        steps = [s.dump() for s in self.steps]
        for s in steps:
            s["thinking"] = s["thinking"].strip()[:STORED_THINKING]
        return steps
