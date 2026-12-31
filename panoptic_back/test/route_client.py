"""The routes of one open project, without the server around them."""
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

    def run(self, action: str, inputs: dict | None = None, **context):
        """The result of an action that ends well."""
        r = self.ok('POST', '/jobs', json={'action': action, 'wait_ms': 30_000,
                                           'context': {**context, 'ui_inputs': inputs or {}}})
        assert r['job']['status'] == 'done', r['job']
        return r['result']
