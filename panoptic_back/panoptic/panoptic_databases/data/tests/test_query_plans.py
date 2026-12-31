"""The frequent queries use an index and never scan a large table. Their SQL is copied here, or
captured from the code with a trace."""
import re

import pytest

from harness import Db
from panoptic.panoptic_databases.data import compaction
from panoptic.panoptic_databases.data.reader import Reader, dead_rows
from panoptic.panoptic_databases.data.table_ids import FILES, FOLDERS, TAGS
from panoptic.panoptic_databases.data.writer import Delete, _place_holders

LARGE = ('contents', 'files', 'instances', 'folders', 'tags',
         'content_values', 'instance_values', 'content_tag_values',
         'instance_tag_values')


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.conn.close()


def _plan(conn, sql, params=()) -> str:
    return ' | '.join(r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params))


def _no_scan(plan: str) -> None:
    """No full scan of a large table; reading a whole covering index is allowed."""
    scanned = [t for t in LARGE if re.search(rf'\bSCAN {t}(?! USING COVERING INDEX)\b', plan)]
    assert not scanned, plan


IDS = '[1, 2]'

# (source, SQL, params, the plan must contain)
HOT = [
    ('reader.load_column, a scalar column',
     "SELECT instance_id, value FROM instance_values WHERE property_id = ? AND deleted = 0 ORDER BY instance_id", (1,),
     'SEARCH instance_values USING PRIMARY KEY (property_id=?)'),
    ('reader.changes_since, tag members of born tags (reader.py, the `any_born` branch)',
     "SELECT property_id, content_id, tag_id, weight, sequence FROM content_tag_values "
     "WHERE tag_id IN (SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0", (IDS, 5),
     'content_tag_values USING INDEX content_tag_values_tag (tag_id=?)'),
    ('reader.changes_since, tag members of born tags, instances',
     "SELECT property_id, instance_id, tag_id, weight, sequence FROM instance_tag_values "
     "WHERE tag_id IN (SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0", (IDS, 5),
     'instance_tag_values USING INDEX instance_tag_values_tag (tag_id=?)'),
    ('files by contents',
     "SELECT id FROM files WHERE content_id IN (SELECT value FROM json_each(?)) AND deleted = 0", (IDS,),
     'SEARCH files USING INDEX files_content (content_id=?)'),
    ('resolver._tag_lists_changed: the tags of a dead list',
     "UPDATE tags SET deleted = 1, sequence = ? WHERE list_id = ? AND deleted = 0", (9, 1),
     'SEARCH tags USING INDEX tags_list (list_id=?)'),
    ('reader.changes_since: contents',
     "SELECT id, kind, hash, sequence FROM contents WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH contents USING INDEX contents_seq (sequence>?)'),
    ('reader.changes_since: instances',
     "SELECT id, sequence FROM instances WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH instances USING INDEX instances_seq (sequence>?)'),
    ('reader.changes_since: files',
     "SELECT id FROM files WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH files USING INDEX files_seq (sequence>?)'),
    ('reader.changes_since: value cells',
     "SELECT property_id, content_id, value, sequence FROM content_values WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH content_values USING INDEX content_values_seq (sequence>?)'),
]


@pytest.mark.parametrize('source, sql, params, want', HOT, ids=[h[0] for h in HOT])
def test_hot_queries_use_their_index(db, source, sql, params, want):
    plan = _plan(db.conn, sql, params)
    # covering or not, it is the same index
    assert want in plan.replace('USING COVERING INDEX', 'USING INDEX'), plan
    _no_scan(plan)


def _traced(conn, run) -> list[str]:
    seen = []
    conn.set_trace_callback(seen.append)
    try:
        run()
    finally:
        conn.set_trace_callback(None)
    return seen


def test_load_column_uses_the_primary_key(db):
    """One primary key range per column."""
    reader = Reader(db.conn)
    for pid in (db.TEXT, db.MONO):
        stmts = [s for s in _traced(db.conn, lambda: reader.load_column(pid))
                 if '_values' in s and s.lstrip().upper().startswith('SELECT')]
        assert stmts
        for sql in stmts:
            plan = _plan(db.conn, sql)
            assert re.search(r'SEARCH \w+_values USING (COVERING INDEX \w+|PRIMARY KEY) '
                             r'\(property_id=\?', plan), plan
            _no_scan(plan)


@pytest.mark.parametrize('table_id, keys', [
    (FILES, {(1, 'a.jpg')}),
    (FOLDERS, {(1, 'a'), ('root', 1)}),
])
def test_places_are_read_by_index(db, table_id, keys):
    """The folder or file at a place is found on its unique index."""
    stmts = [s for s in _traced(db.conn, lambda: _place_holders(db.conn, table_id, keys))
             if 'CROSS JOIN' in s]
    assert stmts
    index = {FILES: ('files_location',), FOLDERS: ('folders_location', 'folders_root')}[table_id]
    for sql in stmts:
        plan = _plan(db.conn, sql)
        _no_scan(plan)
        assert any(i in plan for i in index), plan


def test_dead_rows_read_by_sequence(db):
    """A table with an index on `sequence` reads a range of it; the small ones are scanned."""
    stmts = [s for s in _traced(db.conn, lambda: dead_rows(db.conn, 1))
             if s.lstrip().upper().startswith('SELECT')]
    assert len(stmts) == 13
    for sql in stmts:
        plan = _plan(db.conn, sql)
        table = re.search(r'FROM (\w+)', sql).group(1)
        if table in ('properties', 'property_groups', 'tag_lists',
                     'file_sources'):
            continue
        assert re.search(rf'SEARCH {table} USING (COVERING )?INDEX {table}_(seq|dead) '
                         r'\(sequence>\?', plan), plan
        _no_scan(plan)


def test_erase_dead_cells_uses_the_dead_index(db):
    stmts = [s for s in _traced(db.conn, lambda: compaction.erase(db.conn, []))
             if s.startswith('DELETE') and s.endswith('WHERE deleted = 1')]
    assert len(stmts) == 4  # one per cell table
    for sql in stmts:
        plan = _plan(db.conn, sql)
        table = re.search(r'FROM (\w+)', sql).group(1)
        # dead rows only
        assert f'USING INDEX {table}_dead' in plan or f'USING COVERING INDEX {table}_dead' in plan, plan


def test_hidden_cells_read_the_dead_tags(db):
    """With a dead tag in its list, a column hides its cells through `tags_dead`."""
    db.commit(Delete(TAGS, db.M1), Delete(TAGS, db.A1))
    reader = Reader(db.conn)
    for pid in (db.MONO, db.TAGS):
        stmts = [s for s in _traced(db.conn, lambda: reader.load_column(pid))
                 if '_values' in s and s.lstrip().upper().startswith('SELECT')]
        assert stmts
        for sql in stmts:
            plan = _plan(db.conn, sql)
            assert 'tags_dead' in plan, plan
            _no_scan(plan)


def test_refuse_revive_reads_the_commits_keys(db):
    """A new commit reads only the log rows of its own keys."""
    from panoptic.panoptic_databases.data.writer import Value
    stmts = [s for s in _traced(db.conn, lambda: db.commit(Value(db.NUM, 1, 5)))
             if 'FROM temp.resolve_pending p CROSS JOIN' in s and 'json_each' in s]
    assert stmts
    for sql in stmts:
        plan = _plan(db.conn, sql)
        assert 'SEARCH p USING PRIMARY KEY (table_id=?)' in plan, plan
        assert 'SEARCH l USING PRIMARY KEY (table_id=? AND k1=?' in plan, plan
        assert 'SCAN l' not in plan and 'entity_log_commit' not in plan, plan
