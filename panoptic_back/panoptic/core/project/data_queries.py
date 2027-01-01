"""Reads of data.db that its `Reader` does not offer. The only SQL of the backend on the files of a project;
read only."""
import json


def _json(ids) -> str:
    return json.dumps([int(i) for i in ids])


def deleted_folders(conn, source_id: int) -> set[tuple[int | None, str]]:
    """The places `(parent, name)` the deleted folders of a source keep until they are erased."""
    return set(conn.execute("SELECT parent, name FROM folders WHERE source_id = ? AND deleted = 1", (source_id,)))


def deleted_files(conn, folder_ids) -> set[tuple[int, str]]:
    """The places `(folder, name)` the deleted files of these folders keep until they are erased."""
    return set(conn.execute("SELECT folder_id, name FROM files WHERE deleted = 1 AND folder_id IN "
                            "(SELECT value FROM json_each(?))", (_json(folder_ids),)))


def known(conn, table: str, ids=None) -> set[int]:
    """The ids of a table that have a row, deleted ones included; among `ids` when given."""
    if table not in ('contents', 'files', 'file_sources', 'instances'):
        raise ValueError(table)
    if ids is None:
        return {r[0] for r in conn.execute(f'SELECT id FROM {table}')}
    return {r[0] for r in conn.execute(
        f'SELECT id FROM {table} WHERE id IN (SELECT value FROM json_each(?))', (_json(ids),))}


def root_contents(conn, after: int = 0) -> list[int]:
    """The alive images, not their subcontents, with an id above `after`."""
    return [r[0] for r in conn.execute(
        'SELECT id FROM contents WHERE deleted = 0 AND id > ? AND id NOT IN (SELECT content_id FROM content_zones) '
        'ORDER BY id', (after,))]


def contents_only_in_sources(conn, source_ids) -> list[int]:
    """Alive contents that have a file in these sources and no file in another alive source.

    File and folder rows count whether deleted or not: a folder deleted in Panoptic leaves its source
    the only one of its contents."""
    sources = _json(source_ids)
    return [r[0] for r in conn.execute(
        'SELECT f.content_id FROM files f '
        'JOIN contents c ON c.id = f.content_id AND c.deleted = 0 '
        'JOIN folders fo ON fo.id = f.folder_id '
        'JOIN file_sources s ON s.id = fo.source_id AND s.deleted = 0 '
        'GROUP BY f.content_id '
        'HAVING SUM(s.id IN (SELECT value FROM json_each(?))) > 0 '
        'AND SUM(s.id NOT IN (SELECT value FROM json_each(?))) = 0 '
        'ORDER BY f.content_id', (sources, sources))]


def counts(conn) -> dict[str, int]:
    """`{instances, contents, subcontents, files, contents_with_instance}`, what is alive."""
    one = lambda sql: conn.execute(sql).fetchone()[0]
    zones = one('SELECT count(*) FROM content_zones z JOIN contents c ON c.id = z.content_id WHERE c.deleted = 0')
    return {
        'instances': one('SELECT count(*) FROM instances WHERE deleted = 0'),
        'contents': one('SELECT count(*) FROM contents WHERE deleted = 0') - zones,
        'subcontents': zones,
        'files': one('SELECT count(*) FROM files WHERE deleted = 0'),
        'contents_with_instance': one(
            'SELECT count(DISTINCT ic.content_id) FROM instance_contents ic '
            'JOIN instances i ON i.id = ic.instance_id AND i.deleted = 0 '
            'JOIN contents c ON c.id = ic.content_id AND c.deleted = 0'),
    }


def folder_contents(conn) -> dict[int, set[int]]:
    """Folder → its alive contents, those of its subfolders left out."""
    out: dict[int, set[int]] = {}
    for folder_id, content_id in conn.execute('SELECT folder_id, content_id FROM files WHERE deleted = 0'):
        out.setdefault(folder_id, set()).add(content_id)
    return out


def sources_of_project_db(conn) -> set[int]:
    """The sources `project.db` keeps something for."""
    return {r[0] for r in conn.execute('SELECT source_id FROM source_access UNION SELECT source_id FROM scans '
                                       'UNION SELECT source_id FROM missing_files')}
