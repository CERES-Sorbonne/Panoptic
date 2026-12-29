"""Implementation-agnostic contract harness for the Panoptic HTTP + socket.io API.

Everything here talks to a server over the network only (httpx + python-socketio client);
nothing imports the panoptic package, so the same suite runs against the Python reference
backend and the Rust port.

The server process, HTTP client, socket recorder and fixture images are in
``test/server_harness.py`` (shared with ``live/``); here: ``Normalizer`` + ``Golden``
(placeholder substitution and golden JSON record / compare).
"""
from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from server_harness import (   # noqa: F401 (re-exported to the suite)
    Api, ServerProcess, SocketRecorder, make_fixture_images,
)

# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

UUID_RE = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
HEX32_RE = re.compile(r'\b[0-9a-f]{32}\b')

#: keys whose (non-null) value is time-dependent
VOLATILE_KEYS = {'timestamp', 'started_at', 'elapsed', 'rate', 'eta_seconds', 'last_synced_at',
                 'connected_at', 'migrated_at', 'created_at', 'ended_at', 'ms'}


class Normalizer:
    """Turns a response into a stable, implementation-agnostic JSON value.

    - temp paths -> <TMP>, <IMAGES>, <PROJECT>  (realpath variants too: macOS /private/var)
    - registered values (project id, user ids, ...) -> their placeholder
    - remaining UUIDs -> <uuid>
    - fixture sha1s -> <sha1:first/relative/path.png>  (also as dict keys)
    - VOLATILE_KEYS values -> <volatile>
    Instance / file / content ids are NOT deterministic in the python backend (parallel import,
    ids allocated in completion order), so tests map them with ``inst()`` / ``file()`` /
    ``content()`` to <inst:relpath> / <file:relpath> / <content:relpath> using the maps built
    after import.
    """

    def __init__(self):
        self.path_subs: list[tuple[str, str]] = []
        self.values: dict[str, str] = {}
        self.sha1: dict[str, str] = {}
        self.inst_map: dict[int, str] = {}
        self.file_map: dict[int, str] = {}
        self.content_map: dict[int, str] = {}

    def add_path(self, path: Path | str, placeholder: str):
        for p in {str(path), os.path.realpath(str(path))}:
            self.path_subs.append((p, placeholder))
        # longest first so <IMAGES> wins over <TMP>
        self.path_subs.sort(key=lambda x: -len(x[0]))

    def register(self, value: str, placeholder: str):
        if value:
            self.values[value] = placeholder

    def set_sha1s(self, sha1_to_paths: dict[str, list[str]]):
        self.sha1 = {s: f'<sha1:{paths[0]}>' for s, paths in sha1_to_paths.items()}

    def inst(self, i):
        return self.inst_map.get(i, f'<inst:?{i}>') if isinstance(i, int) else i

    def file(self, i):
        return self.file_map.get(i, f'<file:?{i}>') if isinstance(i, int) else i

    def content(self, i):
        return self.content_map.get(i, f'<content:?{i}>') if isinstance(i, int) else i

    def _str(self, s: str) -> str:
        if s in self.values:
            return self.values[s]
        if s in self.sha1:
            return self.sha1[s]
        if len(s) == 42 and s[0] == s[-1] == '"' and s[1:-1] in self.sha1:   # JSON-encoded sha1
            return f'"{self.sha1[s[1:-1]]}"'
        for p, ph in self.path_subs:
            if p in s:
                s = s.replace(p, ph)
        for v, ph in self.values.items():
            if len(v) >= 8 and v in s:
                s = s.replace(v, ph)
        s = UUID_RE.sub('<uuid>', s)
        return s

    def __call__(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                nk = self._str(k) if isinstance(k, str) else k
                if k in VOLATILE_KEYS and v is not None:
                    out[nk] = '<volatile>'
                else:
                    out[nk] = self(v)
            return out
        if isinstance(obj, (list, tuple)):
            return [self(v) for v in obj]
        if isinstance(obj, str):
            return self._str(obj)
        if isinstance(obj, float) and obj.is_integer():
            return obj  # keep floats as floats (json distinguishes 1 and 1.0 for us)
        return obj


def sort_key(v: Any) -> str:
    return json.dumps(v, sort_keys=True)


def sorted_list(items: Iterable, key: Callable | None = None) -> list:
    return sorted(items, key=key or sort_key)


# ---------------------------------------------------------------------------
# Golden files
# ---------------------------------------------------------------------------

class GoldenMismatch(AssertionError):
    pass


class Golden:
    def __init__(self, directory: Path, record: bool):
        self.dir = directory
        self.record = record
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return self.dir / f'{name}.json'

    @staticmethod
    def dumps(obj: Any) -> str:
        return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + '\n'

    def check(self, name: str, data: Any) -> None:
        text = self.dumps(data)
        path = self.path(name)
        if self.record:
            path.write_text(text, encoding='utf-8')
            return
        if not path.exists():
            raise GoldenMismatch(f'golden {path.name} missing — run with --record against the python backend')
        expected = path.read_text(encoding='utf-8')
        if expected != text:
            diff = ''.join(difflib.unified_diff(
                expected.splitlines(True), text.splitlines(True),
                fromfile=f'golden/{path.name}', tofile='actual', n=3))
            raise GoldenMismatch(f'response differs from golden {path.name}:\n{diff[:12000]}')
