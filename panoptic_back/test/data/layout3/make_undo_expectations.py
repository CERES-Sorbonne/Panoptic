"""HISTORICAL, DOES NOT RUN: it needs the v2 data layer (DataReader / DataWriter, entity_schema
logs), deleted in layout3_plan.md step 8. Kept only as the record of how the frozen fixtures
next to it were made; never regenerate them.

Freeze what v2 undo and redo do on the `full` fixture, for the layout 3 migration test
(notes/layout3_plan.md step 6, check (c)).

For each author (alice, bob, and None: the authorless stack of the system and plugin commits),
on a fresh copy of `v2/full`: undo until nothing is left, then redo until nothing is left.
Each step records the commit the route flipped and how `/instances/values` changed (cells set
and cells cleared, against the step before; the first step against `expected.json`).

Written with today's code (the old data layer, deleted in step 8), so the result is frozen as
`v2/full/undo_redo.json` and this script is only kept to show how it was made. Run from
``panoptic_back``::

    .venv/bin/python test/data/layout3/make_undo_expectations.py
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACK = HERE.parents[2]
sys.path.insert(0, str(BACK))

from fastapi import HTTPException  # noqa: E402

from panoptic.core.project.project import Project  # noqa: E402
from panoptic.routes import project_routes as R  # noqa: E402

FIXTURE = HERE / 'v2' / 'full'
AUTHORS = ('alice', 'bob', None)


def values(p: Project) -> dict:
    insts = [i.id for i in p.get_instances()]
    props = [pr.id for pr in p.get_properties()]
    body = R.get_instance_values_batch(R.InstanceValuesRequest(ids=insts, prop_ids=props), project=p)
    body = body if isinstance(body, dict) else json.loads(body.body)
    return {f'{i}:{pid}': v for i, cells in body.items() for pid, v in cells.items() if v is not None}


def run(author, work: Path) -> list:
    folder = work / f'full_{author}'
    shutil.copytree(FIXTURE, folder)
    p = Project(folder)
    steps = []
    try:
        before = values(p)
        for op, route in (('undo', R.undo_route), ('redo', R.redo_route)):
            while True:
                try:
                    commit = json.loads(route(project=p, user_id=author).body)['id']
                except HTTPException:
                    break
                after = values(p)
                steps.append({
                    'op': op, 'commit': commit,
                    'set': {k: v for k, v in after.items() if before.get(k) != v},
                    'cleared': sorted(k for k in before if k not in after),
                })
                before = after
    finally:
        p.close()
    return steps


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix='layout3_undo_'))
    out = {str(a): run(a, work) for a in AUTHORS}
    (FIXTURE / 'undo_redo.json').write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print({a: len(s) for a, s in out.items()})


if __name__ == '__main__':
    main()
