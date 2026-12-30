import sys
from pathlib import Path

_ROOT = Path(__file__).parents[3]
sys.path[:0] = [str(_ROOT), str(_ROOT / 'panoptic_back'), str(_ROOT / 'panoptic_databases/data/tests')]   # the last for `harness`
