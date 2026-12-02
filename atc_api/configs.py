"""Saved perimeter configurations: Region A, the boundary lights' roles and the training settings for one network.

A configuration is what the perimeter page saves for a package (opened from the SUMA Simulate panel) and what the
SUMA Run panel will run with later. The perimeter is checked when it is saved, so only a trainable one is kept, with
the file the trainer reads (`perimeter`).

    outputs/configs/<id>.json
"""
import json
from pathlib import Path
import re
import threading
import uuid

from atc_api import settings
from atc_api.jobs import _write_json, now

CONFIG_ID = re.compile(r'^[0-9a-f]{12}$')


class ConfigStore:
    def __init__(self, root: Path = settings.CONFIGS_DIR):
        self.root = root
        self.lock = threading.Lock()

    def get(self, config_id: str) -> dict | None:
        path = self.root / f'{config_id}.json'
        if not CONFIG_ID.match(config_id) or not path.is_file():
            return None
        return json.loads(path.read_text(encoding='utf-8'))

    def all(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        configs = [self.get(p.stem) for p in self.root.glob('*.json')]
        return sorted((c for c in configs if c), key=lambda c: c['updated_at'], reverse=True)

    def save(self, record: dict, config_id: str | None = None) -> dict:
        """A new configuration, or (`config_id`) a new version of one, keeping its id and creation time."""
        with self.lock:
            old = self.get(config_id) if config_id else None
            record = record | {'_id': old['_id'] if old else uuid.uuid4().hex[:12],
                               'created_at': old['created_at'] if old else now(), 'updated_at': now()}
            self.root.mkdir(parents=True, exist_ok=True)
            _write_json(self.root / f'{record["_id"]}.json', record)
        return record
