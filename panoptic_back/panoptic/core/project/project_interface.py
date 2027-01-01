"""What project.db keeps: the name of the project, the settings, the tabs of the users, the state of the sources.

The owner of a setting is a user, `plugin.<name>`, or `system` for the application."""
from contextlib import contextmanager
from typing import Any, Iterator

from panoptic.core.errors import NotFoundError
from panoptic.core.file_source.iiif_config import masked_access
from panoptic.core.project.project_conns import ProjectConns
from panoptic.panoptic_databases.data.reader import Reader as DataReader
from panoptic.panoptic_databases.project.reader import Project, Reader
from panoptic.panoptic_databases.project.writer import Writer


class ProjectInterface:
    def __init__(self, conns: ProjectConns):
        self._conns = conns

    @contextmanager
    def _open(self) -> Iterator[tuple[Reader, Writer]]:
        with self._conns.project() as conn:
            yield Reader(conn), Writer(conn)

    def project(self) -> Project:
        with self._open() as (reader, _writer):
            return reader.project()

    def set_name(self, name: str) -> None:
        with self._open() as (reader, writer):
            writer.set_project(name, reader.project().description)

    # --- Settings

    def settings(self, owner: str) -> dict[str, Any]:
        with self._open() as (reader, _writer):
            return reader.settings(owner)

    def set_settings(self, owner: str, values: dict[str, Any]) -> None:
        """Null forgets a key, the others stay."""
        with self._open() as (_reader, writer):
            writer.set_settings(owner, values)

    # --- Tabs. A user sees and writes their own only

    def tabs(self, user_id: str) -> list[dict]:
        with self._open() as (reader, _writer):
            return [{'id': t.id, 'state': t.state, 'selection': reader.selection(t.id)} for t in reader.tabs(user_id)]

    def put_tab(self, tab_id: str, user_id: str, state: dict) -> None:
        with self._open() as (reader, writer):
            tab = reader.tab(tab_id)
            if tab is not None and tab.user_id != user_id:
                raise NotFoundError('tab', [tab_id])
            writer.put_tab(tab_id, user_id, state)

    def set_selection(self, tab_id: str, user_id: str, selection: Any) -> None:
        with self._open() as (reader, writer):
            self._own(reader, tab_id, user_id)
            writer.set_selection(tab_id, selection)

    def delete_tab(self, tab_id: str, user_id: str) -> None:
        with self._open() as (reader, writer):
            self._own(reader, tab_id, user_id)
            writer.delete_tab(tab_id)

    @staticmethod
    def _own(reader: Reader, tab_id: str, user_id: str) -> None:
        tab = reader.tab(tab_id)
        if tab is None or tab.user_id != user_id:
            raise NotFoundError('tab', [tab_id])

    # --- Sources

    def source_status(self, source_id: int) -> dict:
        """`{access, missing, last_scan}`: how the source is reached, without its secrets, the ids of its missing
        files, those deleted in Panoptic left out, and its last recorded scan."""
        with self._open() as (reader, _writer), self._conns.data() as data:
            scans = reader.scans(source_id)
            last = scans[0] if scans else None
            return {'access': masked_access(reader.source_access(source_id)),
                    'missing': [f['id'] for f in DataReader(data).files(ids=reader.missing_files(source_id))],
                    'last_scan': last and {'started_at': last.started_at, 'finished_at': last.finished_at,
                                           'result': last.result, 'error': last.error}}
