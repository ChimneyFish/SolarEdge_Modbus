"""config.json: connection, meter roles, battery capacity, system size and tariff (written by the GUI)."""
from __future__ import annotations

import json
import threading
from pathlib import Path


class Config:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.data = self._load()

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def update(self, **values):
        """Merge values into the file (re-read first, so concurrent edits of other keys survive). Atomic write."""
        with self._lock:
            d = self._load()
            d.update(values)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, indent=2) + "\n")
            tmp.replace(self.path)
            self.data = d
