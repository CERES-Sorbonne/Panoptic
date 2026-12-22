"""The hot queries keep their index: every query writes `deleted = 0`, which lets SQLite use the indexes made
partial on it.

Each statement is the one the code runs (copied, its source named), or captured from the code
with a trace callback. A plan must name its index and must not SCAN a large base table."""
import re

import pytest

from datadb_harness import Db
from panoptic_datadb.reader import Reader, dead_rows, live_count, erase_dead_cells
from panoptic_datadb.table_ids import FILES, FOLDERS, INSTANCES, TAGS
from panoptic_datadb.writer import Delete, held_keys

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
    """No full scan of a large base table (a scan of a covering index is a choice: the vacuum
    reads one entry per distinct tag)."""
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
    ('vacuum.vacuum_in, the tag delete through the index',
     "DELETE FROM content_tag_values WHERE tag_id IN (SELECT value FROM json_each(?)) "
     "AND deleted = 0", (IDS,),
     'content_tag_values USING INDEX content_tag_values_tag (tag_id=?)'),
    ('vacuum.vacuum_in, instances',
     "DELETE FROM instance_tag_values WHERE tag_id IN (SELECT value FROM json_each(?)) "
     "AND deleted = 0", (IDS,),
     'instance_tag_values USING INDEX instance_tag_values_tag (tag_id=?)'),
    ('vacuum.vacuum_in, the dead tags of the tag tables',
     "SELECT DISTINCT tag_id FROM content_tag_values WHERE +tag_id IN (SELECT id FROM tags WHERE deleted = 1) "
     "AND deleted = 0", (),
     'content_tag_values USING INDEX content_tag_values_tag'),
    ('writer._content_used_after: files by content',
     "SELECT id FROM files WHERE content_id = ? AND deleted = 0", (1,),
     'SEARCH files USING INDEX files_content (content_id=?)'),
    ('plugin_api / file_reads / importer: files by contents',
     "SELECT id FROM files WHERE content_id IN (SELECT value FROM json_each(?)) AND deleted = 0", (IDS,),
     'SEARCH files USING INDEX files_content (content_id=?)'),
    ('resolver._tag_lists_changed: tags of a list',
     "SELECT id FROM tags WHERE list_id = ? AND deleted = 0", (1,),
     'SEARCH tags USING INDEX tags_list (list_id=?)'),
    ('resolver._tag_lists_changed: the tags of a dead list go',
     "DELETE FROM tags WHERE list_id = ? AND deleted = 0", (1,),
     'SEARCH tags USING INDEX tags_list (list_id=?)'),
    ('resolver: count of a list\'s tags',
     "SELECT count(*) FROM tags WHERE list_id = ? AND deleted = 0", (1,),
     'tags USING INDEX tags_list (list_id=?)'),
    ('a folder by (parent, name)',
     "SELECT id FROM folders WHERE parent = ? AND name = ? AND deleted = 0", (1, 'a'),
     'SEARCH folders USING INDEX folders_location (parent=? AND name=?)'),
    ('adapter_writes: the subfolders of a folder',
     "SELECT id, name FROM folders WHERE parent = ? AND deleted = 0", (1,),
     'SEARCH folders USING INDEX folders_location (parent=?)'),
    ('a root folder of a source',
     "SELECT id FROM folders WHERE source_id = ? AND parent IS NULL AND deleted = 0", (1,),
     'SEARCH folders USING INDEX folders_root (source_id=?)'),
    ('a file by (folder_id, name): the rescan join',
     "SELECT id FROM files WHERE folder_id = ? AND name = ? AND deleted = 0", (1, 'a.jpg'),
     'SEARCH files USING INDEX files_location (folder_id=? AND name=?)'),
    ('importer: an instance key',
     "SELECT 1 FROM instances WHERE key = ? AND deleted = 0", ('1',),
     'SEARCH instances USING INDEX instances_key (key=?)'),
    ('reader.changes_since: contents',
     "SELECT id, kind, hash, size, sequence FROM contents WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH contents USING INDEX contents_seq (sequence>?)'),
    ('reader.changes_since: instances',
     "SELECT id, key, sequence FROM instances WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH instances USING INDEX instances_seq (sequence>?)'),
    ('reader.changes_since: files',
     "SELECT id FROM files WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH files USING INDEX files_seq (sequence>?)'),
    ('reader.changes_since: value cells',
     "SELECT property_id, content_id, value, sequence FROM content_values WHERE sequence > ? AND deleted = 0", (1,),
     'SEARCH content_values USING INDEX content_values_seq (sequence>?)'),
    ('writer._held_keys / resolver: is a row alive',
     "SELECT 1 FROM files WHERE id = ? AND deleted = 0", (1,),
     'SEARCH files USING INTEGER PRIMARY KEY (rowid=?)'),
]


@pytest.mark.parametrize('source, sql, params, want', HOT, ids=[h[0] for h in HOT])
def test_hot_queries_use_their_index(db, source, sql, params, want):
    plan = _plan(db.conn, sql, params)
    # a covering index is the same index: whether one is covering depends on the columns read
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
    """The statements `Reader.load_column` really runs: one primary key range per column."""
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
    (INSTANCES, {('k1',)}),
    (FILES, {(1, 'a.jpg')}),
    (FOLDERS, {(1, 'a'), ('root', 1)}),
])
def test_held_keys_reads_by_key(db, table_id, keys):
    """`writer.held_keys` (the unique-key check of every create and rename): the rows holding a
    key are found on the key's unique index, the renames a flip can revert by primary key;
    never a scan."""
    stmts = [s for s in _traced(db.conn, lambda: held_keys(db.conn, table_id, keys))
             if s.lstrip().upper().startswith(('SELECT', 'WITH'))]
    logs = [s for s in stmts if 'entity_log' in s]
    rows = [s for s in stmts if 'CROSS JOIN' in s and 'entity_log' not in s]
    assert logs and rows
    for sql in logs:
        plan = _plan(db.conn, sql)
        _no_scan(plan)
        assert 'USING INTEGER PRIMARY KEY' in plan or 'USING PRIMARY KEY' in plan, plan
    index = {INSTANCES: ('instances_key',), FILES: ('files_location',),
             FOLDERS: ('folders_location', 'folders_root')}[table_id]
    for sql in rows:
        plan = _plan(db.conn, sql)
        _no_scan(plan)
        assert any(i in plan for i in index), plan


def test_dead_rows_read_by_sequence(db):
    """`reader.dead_rows` (the deletes of `changes_since` and `file_delta`): every table with a
    `*_seq` index reads a sequence range (cell tables take their `*_dead` index), `tags`
    included (a project may hold many tags). The other small tables (schema, `file_sources`)
    have none and are scanned, as `_small_tables` does."""
    for upto in (None, 9):
        stmts = [s for s in _traced(db.conn, lambda: dead_rows(db.conn, 1, upto))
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
    stmts = [s for s in _traced(db.conn, lambda: erase_dead_cells(db.conn, below=5))
             if s.lstrip().upper().startswith(('DELETE', 'SELECT MAX'))]
    assert len(stmts) == 8   # per cell table: the highest erased sequence, then the delete
    for sql in stmts:
        plan = _plan(db.conn, sql)
        table = re.search(r'FROM (\w+)', sql).group(1)
        assert f'{table}_dead' in plan, plan
        _no_scan(plan)


def test_live_count_reads_the_dead_index(db):
    """`reader.live_count`: a bare b-tree count minus a count of the `<t>_dead` index."""
    for table in ('contents', 'files', 'instances', 'tags'):
        stmts = _traced(db.conn, lambda: live_count(db.conn, table))
        assert len(stmts) == 1
        plan = _plan(db.conn, stmts[0])
        assert f'USING COVERING INDEX {table}_dead' in plan, plan


def test_level_counts_subcontents_read_the_dead_contents(db):
    """`file_reads.level_counts`: the dead subcontents through `contents_dead`, no scan of
    `contents` (the bare zone count is a b-tree count)."""
    plan = _plan(db.conn, "SELECT COUNT(*) FROM contents c INDEXED BY contents_dead CROSS JOIN "
                          "content_zones z ON z.content_id = c.id WHERE c.deleted = 1")
    assert 'contents_dead' in plan, plan
    _no_scan(plan)


def test_hidden_cells_read_the_dead_tags(db):
    """With a dead tag in the list, `load_column` hides its cells through `tags_dead`."""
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
    """`resolver._refuse_revive` (every new commit) reads only the commit's keys of each entity
    table from the pending table, then the log by primary key: never every log row of the
    commit per table (a 100k-cell clear went 0.81 -> 0.60 s), nor every log row of a table."""
    from panoptic_datadb.writer import Value
    stmts = [s for s in _traced(db.conn, lambda: db.commit(Value(db.NUM, 1, 5)))
             if 'FROM temp.resolve_pending p CROSS JOIN' in s and 'json_each' in s]
    assert stmts
    for sql in stmts:
        plan = _plan(db.conn, sql)
        assert 'SEARCH p USING PRIMARY KEY (table_id=?)' in plan, plan
        assert 'SEARCH l USING PRIMARY KEY (table_id=? AND k1=?' in plan, plan
        assert 'SCAN l' not in plan and 'entity_log_commit' not in plan, plan
