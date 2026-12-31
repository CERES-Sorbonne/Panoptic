"""A client of a real backend: over HTTP only, as the front. `Copy` is what a client keeps of a project: it loads it
once, then follows it with `/delta`."""
import json
import time
from urllib.parse import parse_qsl, quote

from server_harness import Api


class Refused(AssertionError):
    def __init__(self, response):
        self.status = response.status_code
        super().__init__(f'{response.request.method} {response.request.url}: {self.status} {response.text[:1500]}')


class Client:
    def __init__(self, url: str, connection_id: str | None = None):
        self.api = Api(url, connection_id)

    def call(self, method: str, path: str, body=None, raw: bool = False, project: bool = True, **more):
        if body is not None:
            more['json'] = body
        path, _, query = path.partition('?')   # httpx drops it when it is given parameters
        more['params'] = dict(parse_qsl(query))
        response = self.api.request(method, path, project=project, **more)
        if response.status_code >= 400:
            raise Refused(response)
        return response if raw else response.json()

    def get(self, path, **more):
        return self.call('GET', path, **more)

    def post(self, path, body=None, **more):
        return self.call('POST', path, body, **more)

    def lines(self, path) -> list[dict]:
        return [json.loads(line) for line in self.get(path, raw=True).content.splitlines()]

    def run(self, action: str, inputs: dict | None = None, **context):
        """Start an action, wait for its end, and give its result."""
        started = self.post('/jobs', {'action': action, 'context': {'ui_inputs': inputs or {}, **context},
                                      'wait_ms': 10_000})
        job, result = started['job'], started['result']
        deadline = time.monotonic() + 60
        while job['status'] not in ('done', 'failed', 'cancelled'):
            assert time.monotonic() < deadline, job
            time.sleep(0.05)
            job = self.get(f"/jobs/{quote(job['id'], safe='')}")
        assert job['status'] == 'done', job
        if result is None:
            # bytes, or an action that ended after the wait; nothing when the answer above had it all
            response = self.api.request('GET', f"/jobs/{quote(job['id'], safe='')}/result", project=True)
            result = None if response.status_code == 404 else response.json() if 'json' in response.headers['content-type'] else response
        return result

    def commit(self, **parts) -> dict:
        return self.post('/commit', parts)

    def idle(self) -> None:
        """Wait until nothing runs."""
        deadline = time.monotonic() + 60
        while any(j['status'] in ('queued', 'running') for j in self.get('/jobs')):
            assert time.monotonic() < deadline
            time.sleep(0.05)


KINDS = ('instance', 'content', 'subcontent', 'file')
SMALL = ('file_sources', 'folders', 'property_groups', 'properties', 'tag_lists', 'tags')


def _by_id(kind: str, table: dict) -> dict:
    if kind == 'instance':
        o = table['offsets']
        return {i: table['content_ids'][o[k]:o[k + 1]] for k, i in enumerate(table['ids'])}
    rest = [table[c] for c in table if c != 'ids']
    return {i: tuple(json.dumps(c[k]) for c in rest) for k, i in enumerate(table['ids'])}


class Copy:
    def __init__(self, client: Client):
        self.client = client
        self.load()

    def load(self) -> None:
        state = self.client.get('/state')
        self.sequence = state['sequence']
        self.small = {part: {r['id']: r for r in state[part]} for part in SMALL}
        self.rows = {kind: {} for kind in KINDS}
        for kind in KINDS:
            head, *parts = self.client.lines(f'/rows/{kind}')
            for part in parts:
                self.rows[kind] |= _by_id(kind, part)
            assert head['count'] == len(self.rows[kind])
        self.values = {}
        for pid in self.small['properties']:
            self.load_column(pid)

    def load_column(self, pid: int) -> None:
        _head, *parts = self.client.lines(f'/columns/{pid}')
        self.values[pid] = {i: _cell(v) for part in parts for i, v in zip(part['ids'], part['values'])}

    def follow(self) -> 'Copy':
        delta = self.client.get(f'/delta?since={self.sequence}')
        if delta['reset']:
            self.load()
            return self
        self.sequence = delta['sequence']
        for part in SMALL:
            if part in delta:
                self.small[part] = {r['id']: r for r in delta[part]}
        for kind, ids in delta['deleted'].items():
            for i in ids:
                self.rows[kind].pop(i, None)
                if kind == 'content':
                    self.rows['subcontent'].pop(i, None)
        for kind, table in delta['rows'].items():
            self.rows[kind] |= _by_id(kind, table)
        for column in delta['values']:
            cells = self.values.setdefault(column['property_id'], {})
            for i, v in zip(column['ids'], column['values']):
                if _cell(v) is None:
                    cells.pop(i, None)
                else:
                    cells[i] = _cell(v)
        for pid in list(self.values):
            if pid not in self.small['properties']:
                del self.values[pid]
        for pid, prop in self.small['properties'].items():
            if pid not in self.values:
                self.load_column(pid)
            alive = self.rows['instance'] if prop['mode'] == 'instance' else {
                **self.rows['content'], **self.rows['subcontent']}
            cells = {i: v for i, v in self.values[pid].items() if i in alive}
            if prop['tag_list_id'] is not None:   # a deleted tag leaves the cells
                cells = {i: v for i, cell in cells.items() if (v := self._alive_tags(cell))}
            self.values[pid] = cells
        return self

    def _alive_tags(self, cell):
        tags = self.small['tags']
        if isinstance(cell, int):
            return cell if cell in tags else None
        return [t for t in cell if (t[0] if isinstance(t, list) else t) in tags]

    def view(self) -> dict:
        return {'small': self.small, 'rows': self.rows, 'values': self.values}

    def column(self, name: str) -> dict:
        pid, = (i for i, p in self.small['properties'].items() if p['name'] == name)
        return self.values[pid]


def _cell(value):
    if isinstance(value, list) and value and isinstance(value[0], (int, list)):
        return sorted(value)
    return value or None if isinstance(value, list) else value
