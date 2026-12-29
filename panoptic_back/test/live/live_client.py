"""Clients of a real backend that keep a local copy of a project, as the front does.

A `LiveClient` loads the project once, then moves its copy (`Replica`) only when a `changed` event
of the store `data` reaches its socket: it asks `/delta` from its own sequence and applies the
answer. It never polls. `assert_synced` compares the copy with a fresh load made by a client that
has just arrived: a missed event, a delta that leaves something out and a delta that sends too much
all show as a difference.

What a client does with a delta (`Replica.apply`), and all it may need to know:

1. the deleted rows first, then the rows and the cells sent (null: an empty cell);
2. a deleted property takes its values with it, a deleted row its values;
3. a property the copy did not have (new, or back after an undo) has its columns read: the delta
   does not send the values it already had;
4. `reset` (in the event or as the answer) means: load again.

Nothing here imports the panoptic package.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote

from server_harness import Api, SocketRecorder

LEVELS = ('instance', 'file', 'subimage')
#: the level a property of each mode is written at by `set_value`
LEVEL_OF_MODE = {'id': 'instance', 'sha1': 'file'}
#: the parts of the structure
PARTS = ('file_sources', 'folders', 'property_groups', 'properties', 'tags')
#: seconds an event may take to reach a client
EVENT_TIMEOUT = 10
#: the system properties the import writes as values of the file
STORED_SYSTEM = ('width', 'height', 'format')
#: how a job is over
ENDED = ('done', 'failed', 'cancelled')

#: every (method, path) the live clients called, for test_zz_route_coverage.py
CALLS: set[tuple[str, str]] = set()
#: the action of every job they started
ACTIONS: set[str] = set()


def _text(response) -> str:
    try:
        return response.text
    except Exception:   # a stream: its body was read by lines
        return ''


class RequestFailed(AssertionError):
    def __init__(self, response):
        self.response = response
        self.status = response.status_code
        super().__init__(f'{response.request.method} {response.request.url} -> '
                         f'{response.status_code} {_text(response)[:1000]}')


class RecordingApi(Api):
    """`Api` that notes the routes it calls."""

    def request(self, method, path, *, project=False, **kw):
        prefix = '/projects/{project_id}' if project else ''
        CALLS.add((method, prefix + path))
        return super().request(method, path, project=project, **kw)


# ---------------------------------------------------------------------------------------------
# The copy of a project
# ---------------------------------------------------------------------------------------------

def _put(cells: dict, key, value) -> None:
    """Set a cell. A tag list is a set: sorted; an empty one is an empty cell."""
    if isinstance(value, list):
        value = sorted(value) or None
    if value is None:
        cells.pop(key, None)
    else:
        cells[key] = value


def _rows(line: dict) -> dict[int, dict]:
    """The rows of a line of a level -> {id: row}."""
    keys = [k for k, v in line.items() if isinstance(v, list) and k not in ('ids', 'deleted', 'values')]
    return {i: {k: line[k][n] for k in keys} for n, i in enumerate(line['ids'])}


@dataclass
class Replica:
    """What a client knows of data.db at `sequence`."""
    sequence: int = 0
    structure: dict = field(default_factory=lambda: {part: {} for part in PARTS})   # part -> {id: row}
    rows: dict = field(default_factory=lambda: {lv: {} for lv in LEVELS})           # level -> {id: row}
    cells: dict = field(default_factory=lambda: {lv: {} for lv in LEVELS})   # level -> {(property, row): value}

    folders = property(lambda self: self.structure['folders'])
    file_sources = property(lambda self: self.structure['file_sources'])
    property_groups = property(lambda self: self.structure['property_groups'])
    properties = property(lambda self: self.structure['properties'])
    tags = property(lambda self: self.structure['tags'])
    instances = property(lambda self: self.rows['instance'])
    files = property(lambda self: self.rows['file'])

    # --- full load ---------------------------------------------------------------------------

    @classmethod
    def load(cls, api: Api) -> 'Replica':
        """Read the whole project. The reads are several requests: they start again when the
        project moved in between."""
        for _ in range(20):
            replica = cls()
            try:
                replica._load(api)
            except RequestFailed as e:
                if e.status == 404:   # a property deleted since `/state` named it
                    continue
                raise
            if _json(api.pget('/state'))['sequence'] == replica.sequence:
                return replica
        raise AssertionError('the project never stopped moving during a load')

    def _load(self, api: Api) -> None:
        state = _json(api.pget('/state'))
        self.sequence = state['sequence']
        for part in PARTS:
            self.structure[part] = {r['id']: r for r in state[part]}
        for level in LEVELS:
            for line in _ndjson(api, f'/rows/{level}'):
                if level == 'file':   # the stream holds ids and hashes only
                    line = _json(api.ppost('/rows/file', json={'ids': line['ids']}))
                self.rows[level].update(_rows(line))
        for pid in self.properties:
            self._load_columns(api, pid)

    def _load_columns(self, api: Api, pid: int) -> None:
        """The values of a property, unless they are computed from the rows."""
        prop = self.properties[pid]
        if prop['system_key']:
            levels = ('file',) if prop['system_key'] in STORED_SYSTEM else ()
        else:
            levels = ('instance',) if prop['mode'] == 'id' else ('file', 'subimage')
        for level in levels:
            for line in _ndjson(api, f'/rows/{level}/column/{pid}'):
                for row, value in zip(line['ids'], line['values']):
                    _put(self.cells[level], (pid, row), value)

    # --- delta -------------------------------------------------------------------------------

    def apply(self, delta: dict, api: Api) -> None:
        for part, ids in delta['deleted'].items():
            for i in ids:
                self.structure[part].pop(i, None)
        self._drop_cells(0, delta['deleted']['properties'], LEVELS)
        for level, d in delta['levels'].items():
            for i in d['deleted']:
                self.rows[level].pop(i, None)
            self._drop_cells(1, d['deleted'], [level])

        known = set(self.properties)
        for part in PARTS:
            self.structure[part].update({r['id']: r for r in delta[part]})
        for level, d in delta['levels'].items():
            self.rows[level].update(_rows(d))
            for column in d['values']:
                for row, value in zip(column['ids'], column['values']):
                    _put(self.cells[level], (column['property_id'], row), value)
        for pid in set(self.properties) - known:
            try:
                self._load_columns(api, pid)
            except RequestFailed as e:
                if e.status != 404:   # deleted since: the next delta says so
                    raise
        self.sequence = delta['sequence']

    def _drop_cells(self, key: int, ids, levels) -> None:
        """Forget the cells of properties (`key` 0) or of rows (1)."""
        ids = set(ids)
        if ids:
            for level in levels:
                self.cells[level] = {k: v for k, v in self.cells[level].items() if k[key] not in ids}

    # --- comparison --------------------------------------------------------------------------

    def diff(self, other: 'Replica') -> list[str]:
        """What `self` has wrong, `other` being right. Empty: the same project."""
        out = []
        for name in ('structure', 'rows', 'cells'):
            mine, theirs = getattr(self, name), getattr(other, name)
            for part in mine:
                out += _dict_diff(part if name == 'structure' else f'{name}[{part}]', mine[part], theirs[part])
        return out


def _dict_diff(name: str, mine: dict, theirs: dict) -> list[str]:
    out = [f'{name}[{k}] missing: {theirs[k]}' for k in theirs.keys() - mine.keys()]
    out += [f'{name}[{k}] should be gone: {mine[k]}' for k in mine.keys() - theirs.keys()]
    for k in mine.keys() & theirs.keys():
        a, b = mine[k], theirs[k]
        if a == b:
            continue
        if isinstance(a, dict) and isinstance(b, dict):
            changed = {x: (a.get(x), b.get(x)) for x in a.keys() | b.keys() if a.get(x) != b.get(x)}
            out.append(f'{name}[{k}] (has, should have): {changed}')
        else:
            out.append(f'{name}[{k}] is {a!r}, should be {b!r}')
    return sorted(out)


def _json(response) -> dict | list | None:
    if response.status_code != 200:
        raise RequestFailed(response)
    return response.json()


def _ndjson(api: Api, path: str) -> list[dict]:
    CALLS.add(('GET', '/projects/{project_id}' + path))
    response, lines, _raw = api.stream_ndjson(path)
    if response.status_code != 200:
        raise RequestFailed(response)
    return lines


# ---------------------------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------------------------

class LiveClient:
    """One browser tab: a connection, its user, its socket and its copy of the open project."""

    def __init__(self, url: str, connection_id: str, user_id: str = 'default'):
        self.api = RecordingApi(url, connection_id)
        self.user_id = user_id
        self.sock = SocketRecorder(url, connection_id)
        self.replica = Replica()
        self.reloads = 0        # times the server asked for a full reload
        self._cursor = 0        # events of the socket already followed

    # --- connection --------------------------------------------------------------------------

    def connect(self) -> 'LiveClient':
        """Connected, on no project: a new client is first taken where its user was last."""
        self.sock.connect()
        state = self.sock.wait_for('connection_state')
        if self.user_id != 'default':
            self.post('/connect_user', {'user_id': self.user_id}, project=False)
        last = state['connected_project'] or state['loading_project']
        if last:
            self.post('/close', {'id': last}, project=False)
        return self

    def open(self, project_id: str) -> 'LiveClient':
        """Open the project and load it."""
        mark = self.sock.mark()
        self.api.project_id = project_id
        self.post('/load', {'id': project_id}, project=False)
        self.sock.wait_for('connection_state', lambda s: s['connected_project'] == project_id, since=mark)
        self.reload()
        return self

    def reload(self) -> None:
        self._cursor = self.sock.mark()
        self.replica = Replica.load(self.api)

    def cut(self) -> None:
        """The network drops: the socket is gone, the copy stays."""
        self.sock.disconnect()

    def come_back(self) -> dict:
        """A new socket on the same connection id, and nothing else: the server knows who this is
        and on which project. The copy is kept, the client asks what it missed. Returns the
        `connection_state` it was sent."""
        self.sock = SocketRecorder(self.sock.url, self.api.connection_id)
        self._cursor = 0
        self.sock.connect()
        state = self.sock.wait_for('connection_state',
                                   lambda s: s['connected_project'] == self.api.project_id)
        self._catch_up()
        return state

    def close(self) -> None:
        self.sock.disconnect()
        self.api.close()

    # --- requests: the answer's JSON, RequestFailed when it is not a 200 ---------------------

    def get(self, path: str, project: bool = True, **params):
        return _json(self.api.request('GET', path, project=project, params=params or None))

    def post(self, path: str, body=None, project: bool = True, **params):
        return _json(self.api.request('POST', path, project=project, json=body, params=params or None))

    def put(self, path: str, body=None, project: bool = True, **params):
        return _json(self.api.request('PUT', path, project=project, json=body, params=params or None))

    def delete(self, path: str, project: bool = True, **params):
        return _json(self.api.request('DELETE', path, project=project, params=params or None))

    def upload(self, name: str, content: bytes) -> str:
        """Send a CSV. Returns its `upload_id`."""
        return _json(self.api.request('POST', '/uploads', project=True, files={'file': (name, content)}))['upload_id']

    # --- the write ---------------------------------------------------------------------------

    def commit(self, **payload) -> dict:
        """`{commit_id, sequence, ids}`"""
        return self.post('/commit', payload)

    def new_ids(self, part: str, **payload) -> list[int]:
        """The ids of the new rows of one part of a commit, in the order -1, -2, ..."""
        ids = self.commit(**payload)['ids'][part]
        return [ids[str(-n)] for n in range(1, len(ids) + 1)]

    def new_property(self, dtype: str = 'text', mode: str = 'id', name: str | None = None) -> int:
        return self.new_ids('properties', properties=[
            {'id': -1, 'name': name or f'{dtype} {mode}', 'dtype': dtype, 'mode': mode}])[0]

    def new_tags(self, property_id: int, *names: str) -> list[int]:
        return self.new_ids('tags', tags=[{'id': -n, 'property_id': property_id, 'value': name, 'color': n}
                                          for n, name in enumerate(names, 1)])

    def new_instances(self, *file_ids: int) -> list[int]:
        """One instance per file."""
        return self.new_ids('instances', instances=[{'id': -n, 'file_ids': [f]}
                                                    for n, f in enumerate(file_ids, 1)])

    def set_values(self, property_id: int, values: dict, level: str | None = None) -> dict:
        """Set `{row: value}`, at the level of the property unless another is given."""
        level = level or self.level(property_id)
        return self.commit(values=[column(property_id, level, values)])

    def set_value(self, property_id: int, row_id: int, value, level: str | None = None) -> dict:
        return self.set_values(property_id, {row_id: value}, level)

    def remove(self, **ids) -> dict:
        return self.commit(delete=ids)

    def undo(self) -> dict:
        return self.post('/undo')

    def redo(self) -> dict:
        return self.post('/redo')

    # --- the copy ----------------------------------------------------------------------------

    def level(self, property_id: int) -> str:
        properties = self.replica.properties
        if property_id not in properties:   # made since the last event followed
            properties = {p['id']: p for p in self.get('/state')['properties']}
        return LEVEL_OF_MODE[properties[property_id]['mode']]

    def value(self, property_id: int, row_id: int):
        """The value this client shows for a cell (`None`: empty)."""
        return self.replica.cells[self.level(property_id)].get((property_id, row_id))

    # --- following the server ----------------------------------------------------------------

    def follow(self, sequence: int, timeout: float = EVENT_TIMEOUT) -> None:
        """Follow the `changed` events until the copy is at `sequence`."""
        self.follow_until(lambda copy: copy.sequence >= sequence, f'the project at {sequence}', timeout)

    def follow_until(self, there, what: str, timeout: float = EVENT_TIMEOUT) -> None:
        """Follow the `changed` events until `there(copy)`; `what` says it in the error. The copy
        moves on events only: when none comes, this times out."""
        while not there(self.replica):
            try:
                self.sock.wait_for('changed', lambda e: e['store'] == 'data', since=self._cursor, timeout=timeout)
            except TimeoutError as e:
                raise AssertionError(f'{self.api.connection_id} is at sequence {self.replica.sequence}, '
                                     f'waits for {what}, and no event came: {e}') from None
            self.follow_received()

    def follow_received(self) -> None:
        """Follow the events already here."""
        for index, name, event in self.sock.since(self._cursor):
            self._cursor = index + 1
            if name == 'changed' and event['store'] == 'data':
                self._on_data(event)

    def _on_data(self, event: dict) -> None:
        assert event['project_id'] == self.api.project_id, f'event of another project: {event}'
        if event['reset']:
            self._reset()
        elif event['sequence'] > self.replica.sequence:
            self._catch_up()
            assert self.replica.sequence >= event['sequence'], 'the delta is older than its event'

    def _catch_up(self) -> None:
        delta = self.get('/delta', since=self.replica.sequence, level=LEVELS)
        if delta.get('reset'):
            self._reset()
        else:
            self.replica.apply(delta, self.api)

    def _reset(self) -> None:
        self.reloads += 1
        self.replica = Replica.load(self.api)

    # --- events ------------------------------------------------------------------------------

    def changes(self, store: str, since: int = 0) -> list[dict]:
        """The `changed` events of a store received since a mark."""
        return [e[2] for e in self.sock.since(since, 'changed') if e[2]['store'] == store]

    def wait_changed(self, store: str, since: int, timeout: float = EVENT_TIMEOUT) -> dict:
        return self.sock.wait_for('changed', lambda e: e['store'] == store, since=since, timeout=timeout)

    # --- jobs --------------------------------------------------------------------------------

    def start(self, action: str, inputs: dict | None = None, **more) -> dict:
        """`{job, result}` of a job just started."""
        ACTIONS.add(action)
        return self.post('/jobs', {'action': action, 'context': {'ui_inputs': inputs or {}}, **more})

    def run(self, action: str, **inputs):
        """The result of a job that ends well, in the same answer."""
        answer = self.start(action, inputs, wait_ms=30_000)
        assert answer['job']['status'] == 'done', answer['job']
        return answer['result']

    def count(self, what: str, **inputs):
        return self.run(f'count.{what}', **inputs)['values']

    def follow_job(self, action: str, **inputs) -> dict:
        """Start a queued job and follow it by the events until it is over (the atlas that follows
        an import may still come)."""
        mark = self.sock.mark()
        job = self.start(action, inputs)['job']['id']
        view = self.wait_job(job, since=mark)
        assert view['status'] == 'done', view
        return view

    def wait_job(self, job_id: str, since: int = 0, timeout: float = 60) -> dict:
        """The view of a job once it is over and no other runs."""
        def over(payload):
            return (job_id in {j['id'] for j in payload['jobs']}
                    and all(j['status'] in ENDED for j in payload['jobs']))
        jobs = self.sock.wait_for('jobs', over, since=since, timeout=timeout)['jobs']
        return next(j for j in jobs if j['id'] == job_id)

    @staticmethod
    def job_url(job_id: str) -> str:
        return f'/jobs/{quote(job_id, safe="")}'   # 'GenerateAtlasTask#3'


def column(property_id: int, level: str, values: dict) -> dict:
    """`{row: value}` as a part of the `values` of a commit."""
    return {'property_id': property_id, 'level': level, 'ids': list(values), 'values': list(values.values())}


def assert_synced(observer: Api, *clients: LiveClient) -> Replica:
    """Every client shows the project as a client that has just arrived (`observer`, an API) reads
    it. Returns that state."""
    truth = Replica.load(observer)
    for client in clients:
        client.follow(truth.sequence)
        wrong = client.replica.diff(truth)
        assert not wrong, (f'{client.api.connection_id} followed every event and differs from a fresh '
                           f'load:\n  ' + '\n  '.join(wrong[:40]))
    return truth


# ---------------------------------------------------------------------------------------------
# Route coverage
# ---------------------------------------------------------------------------------------------

def template_regex(template: str) -> re.Pattern:
    """An OpenAPI path template -> a regex of the paths it serves."""
    out = re.escape(template).replace(re.escape('{project_id}'), r'\{project_id\}')
    return re.compile(re.sub(r'\\\{(?!project_id)[^}]*\\\}', '.+', out) + '$')


def uncalled(routes: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """The (method, template) of `routes` that no client called."""
    def called(method, template):
        pattern = template_regex(template)
        return any(m == method and pattern.match(p) for m, p in CALLS)
    return {r for r in routes if not called(*r)}
