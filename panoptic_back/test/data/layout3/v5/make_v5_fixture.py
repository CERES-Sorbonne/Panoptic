"""Made test/data/layout3/v5/data.db: a layout 5 file (user_version 5, names before the rename
of images to contents and paths to files). Runs only against the layout3 package as it was before that
rename (PYTHONPATH to a copy of it), then:
    sqlite3 data.db "INSERT INTO pending_changes (scan_id, file_id, old_image_id, decision, sequence)
                     VALUES (1, 1, 1, NULL, 1); PRAGMA wal_checkpoint(TRUNCATE);"
Kept for the record; the fixture is not rebuilt by the tests.
"""
import sys, hashlib
out = sys.argv[1]
from panoptic.core.databases.layout3 import schema, codec
from panoptic.core.databases.layout3.table_ids import *
from panoptic.core.databases.layout3.writer import Writer, Row, Image, Value, TagRow, Delete
conn = schema.open_data_db(out)
w = Writer(conn)
h = lambda s: codec.hash_from_hex(hashlib.sha1(s.encode()).hexdigest())
w.commit('ui', 'a', [Row(FILE_SOURCES, -1, {'dtype': 'local', 'name': 's', 'root_url': '/r', 'excludes': None, 'metadata': None}),
                     Row(FOLDERS, -2, {'source_id': -1, 'parent': None, 'name': ''}),
                     Image(-3, h('a'), 10), Image(-4, h('b'), 20), Image(-9, h('c'), 30),
                     Row(FILES, -5, {'folder_id': -2, 'image_id': -3, 'name': 'a.jpg', 'created_at': 1}),
                     Row(FILES, -6, {'folder_id': -2, 'image_id': -4, 'name': 'b.jpg', 'created_at': 2}),
                     Row(INSTANCES, -7, {'key': 'k1', 'images': [[-3, -5], [-4, None]]}),
                     Row(INSTANCES, -8, {'key': 'k2', 'images': [[-4, -6]]}),
                     Row(PROPERTIES, -10, {'dtype': 'text', 'mode': 'image', 'name': 'p', 'access': 'write', 'tag_list_id': None, 'system_key': None, 'property_group_id': None}),
                     Row(TAG_LISTS, -11, {'name': 'L'}),
                     Row(TAGS, -12, {'list_id': -11, 'parents': None, 'value': 't', 'color': 1}),
                     Row(PROPERTIES, -13, {'dtype': 'multi_tags', 'mode': 'image', 'name': 'm', 'access': 'write', 'tag_list_id': -11, 'system_key': None, 'property_group_id': None}),
                     ])
ids = dict(conn.execute("SELECT name, id FROM files"))
imgs = [r[0] for r in conn.execute("SELECT id FROM images ORDER BY id")]
props = dict(conn.execute("SELECT name, id FROM properties"))
tag = conn.execute("SELECT id FROM tags WHERE value='t'").fetchone()[0]
w.commit('ui', 'a', [Value(props['p'], imgs[0], 'hello'), TagRow(props['m'], imgs[1], tag),
                     Row(SUBIMAGES, -1, {'image_id': imgs[0], 'x0': 0, 'y0': 0, 'x1': 10, 'y1': 10}),
                     Value(props['p'], imgs[1], 'b')])
w.commit('ui', 'a', [Delete(IMAGES, imgs[2])])
conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
print(conn.execute("PRAGMA user_version").fetchone(), conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
conn.close()
