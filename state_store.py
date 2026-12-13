from __future__ import annotations

import json
from pathlib import Path


class JsonStateStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict | None:
        if not self.path.exists():
            return None
        try:
            return json.loads(self.path.read_text())
        except Exception as e:
            print(f"[state] corrupt, ignoring: {e}")
            return None

    def save(self, state: dict) -> None:
        self.path.write_text(json.dumps(state, indent=2))

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)