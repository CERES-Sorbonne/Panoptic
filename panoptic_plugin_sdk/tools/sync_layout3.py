"""Copy the backend's data.db layout 3 core into the SDK (layout3_plan.md step 7b).

The SDK cannot import `panoptic`, so `panoptic_plugin/db/layout3/` holds copies of the backend
modules, with their imports rewritten: layout 3 imports become relative ones, the v2 structs,
the system property map and the stream models come from `_compat`. Reads, writes, the log
format and the resolver are then the backend's own code.

    python tools/sync_layout3.py           # write the copies
    python tools/sync_layout3.py --check   # exit 1 when a copy differs (the drift test)
"""
import re
import sys
from pathlib import Path

SDK = Path(__file__).resolve().parents[1]
BACKEND = SDK.parent / 'panoptic_back' / 'panoptic' / 'core' / 'databases' / 'layout3'
TARGET = SDK / 'panoptic_plugin' / 'db' / 'layout3'

MODULES = ('errors', 'table_ids', 'codec', 'schema', 'resolver', 'writer', 'reader',
           'adapter', 'adapter_writes', 'placeholders', 'plugin_api')

HEADER = "# Copied from panoptic_back/panoptic/core/databases/layout3/{name}.py by tools/sync_layout3.py.\n" \
         "# Do not edit: change the backend module, then run the tool.\n"

_REWRITES = [
    (re.compile(r'^from panoptic\.core\.databases\.layout3 import ', re.M), 'from . import '),
    (re.compile(r'^from panoptic\.core\.databases\.layout3\.(\w+) import ', re.M), r'from .\1 import '),
    (re.compile(r'^from panoptic\.core\.databases\.data\.models import ', re.M), 'from ._compat import '),
    (re.compile(r'^from panoptic\.core\.databases\.data\.system_properties import ', re.M),
     'from ._compat import '),
    (re.compile(r'^from panoptic\.models\.stream_models import ', re.M), 'from ._compat import '),
    (re.compile(r'^import orjson$', re.M), 'from ._compat import orjson'),
]


def converted(name: str) -> str:
    text = (BACKEND / f'{name}.py').read_text(encoding='utf-8')
    for pattern, repl in _REWRITES:
        text = pattern.sub(repl, text)
    if 'panoptic.' in re.sub(r'#.*|""".*?"""', '', text, flags=re.S).replace('panoptic_plugin', ''):
        for line in text.splitlines():
            if line.lstrip().startswith(('from panoptic', 'import panoptic')):
                raise SystemExit(f"{name}.py: import not rewritten: {line.strip()}")
    return HEADER.format(name=name) + text


def main(argv) -> int:
    check = '--check' in argv
    drift = []
    for name in MODULES:
        out = TARGET / f'{name}.py'
        text = converted(name)
        if check:
            if not out.exists() or out.read_text(encoding='utf-8') != text:
                drift.append(name)
        else:
            out.write_text(text, encoding='utf-8')
    if drift:
        print("layout 3 copies differ from the backend: " + ', '.join(drift) +
              " (run tools/sync_layout3.py)")
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
