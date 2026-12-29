"""The routes of one open project, without the server around them: `ProjectClient(project)` is a
`TestClient` whose helpers write and read as a client does (`/commit`, `/rows`, `/delta`, `/jobs`)."""
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from panoptic.routes import data_routes, deps, errors, job_routes, project_routes

USER = 'alice'


class ProjectClient(TestClient):
    def __init__(self, project, user: str = USER, session: str | None = None):
        app = FastAPI()
        errors.install(app)
        for router in (data_routes.data_router, job_routes.job_router, project_routes.project_router):
            app.include_router(router)
        app.dependency_overrides[deps._project] = lambda: project
        app.dependency_overrides[deps._user_id] = lambda: user
        app.dependency_overrides[deps._session] = lambda: SimpleNamespace(id=session) if session else None
        super().__init__(app, base_url='http://p/projects/p')

    def ok(self, method: str, path: str, **kw):
        """The JSON of an answer that must be a 200."""
        r = self.request(method, path, **kw)
        assert r.status_code == 200, r.text
        return r.json()

    def refused(self, status: int, method: str, path: str, **kw) -> None:
        r = self.request(method, path, **kw)
        assert r.status_code == status, r.text

    def commit(self, status: int = 200, **payload) -> dict:
        r = self.post('/commit', json=payload)
        assert r.status_code == status, r.text
        return r.json()

    def new_property(self, name: str, mode: str = 'id', dtype: str = 'text') -> int:
        ids = self.commit(properties=[{'id': -1, 'name': name, 'dtype': dtype, 'mode': mode}])['ids']
        return ids['properties']['-1']

    def new_tags(self, property_id: int, *values: str) -> list[int]:
        ids = self.commit(tags=[{'id': -k, 'property_id': property_id, 'value': v}
                                for k, v in enumerate(values, 1)])['ids']['tags']
        return [ids[str(-k)] for k in range(1, len(values) + 1)]

    def write(self, level: str, property_id: int, cells: dict, status: int = 200) -> dict:
        """One column of cells: `{row id: value}`."""
        return self.commit(status, values=[column(level, property_id, cells)])

    def lines(self, path: str) -> list[dict]:
        r = self.get(path)
        assert r.status_code == 200, r.text
        return [json.loads(x) for x in r.text.splitlines() if x.strip()]

    def rows(self, level: str) -> dict:
        """The whole level: the lines of `GET /rows/{level}` put together."""
        out = {}
        for line in self.lines(f'/rows/{level}'):
            for k, v in line.items():
                if k in ('total', 'level'):
                    out[k] = v
                else:
                    out.setdefault(k, []).extend(v)
        return out

    def column(self, level: str, property_id: int) -> dict:
        """`{row id: value}` of a whole column."""
        return {i: v for line in self.lines(f'/rows/{level}/column/{property_id}')
                for i, v in zip(line['ids'], line['values'])}

    def sequence(self) -> int:
        return self.ok('GET', '/state')['sequence']

    def delta(self, since: int, *levels: str) -> dict:
        return self.ok('GET', '/delta', params={'since': since, 'level': levels})

    def run(self, action: str, inputs: dict | None = None, **context):
        """The result of an action that ends well."""
        r = self.ok('POST', '/jobs', json={'action': action, 'wait_ms': 30_000,
                                           'context': {**context, 'ui_inputs': inputs or {}}})
        assert r['job']['status'] == 'done', r['job']
        return r['result']

    def count(self, what: str, **inputs):
        """The values of a `count.*` action."""
        return self.run(f'count.{what}', inputs)['values']


def column(level: str, property_id: int, cells: dict) -> dict:
    return {'property_id': property_id, 'level': level, 'ids': list(cells), 'values': list(cells.values())}
