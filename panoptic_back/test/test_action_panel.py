"""The action panel: how actions start, share, stop and end, their progress, results and routes."""
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from panoptic.core.actions import action_job
from panoptic.core.actions.job import CANCELLED, DONE, FAILED, RUNNING, job_status, job_view
from panoptic.core.actions.panel import ActionBusy, JobCancelled
from panoptic.core.actions.progress import ProgressReporter
from panoptic.core.actions.results import ActionError, Clusters, Counts, Done, MapCreated, Ranking, Value
from panoptic.core.project.project import Project
from panoptic.core.task.task import Task
from panoptic.models.action_models import ActionContext, ActionResult, Group, Score, ScoreList
from panoptic.routes import action_routes, project_routes

IMAGES = Path(__file__).parent / 'data' / 'images'
WAIT = 10


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    for task in p.actions.jobs():   # the check of a file with no clean-close stamp
        task.wait()
    p.dismiss_finished_tasks()
    yield p
    p.close()


@pytest.fixture
def client(project):
    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.include_router(action_routes.action_router)
    app.dependency_overrides[project_routes._dep] = lambda: project
    return TestClient(app)


class Gate:
    """An action that runs until `open()`; `entered` counts its runs."""

    def __init__(self, result=None):
        self._open = threading.Event()
        self.entered = threading.Semaphore(0)
        self.runs = 0
        self.result = result

    def open(self):
        self._open.set()

    def __call__(self, ctx, **inputs):
        self.runs += 1
        step = ctx.progress.step('working', total=10)
        step.advance(3)
        self.entered.release()
        while not self._open.wait(0.01):
            ctx.progress.check()
        return self.result


def _until(condition):
    end = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < end, 'timeout'
        time.sleep(0.01)


# --- progress ------------------------------------------------------------------------------------

def test_progress_steps():
    p = ProgressReporter()
    p.plan('a', 'b', 'c')
    with p.step('a', total=4) as step:
        step.advance(1)
        step.advance(1, failed=1)
        assert p.running_step()['fraction'] == 0.75
    p.step('extra', 'not planned')
    p.step('b')
    p.done()
    assert [(s['key'], s['status']) for s in p.steps()] == [
        ('a', 'done'), ('extra', 'done'), ('b', 'done'), ('c', 'skipped')]


def test_progress_step_that_raises():
    p = ProgressReporter()
    with pytest.raises(ValueError):
        with p.step('a'):
            raise ValueError('no')
    assert p.steps()[0]['status'] == 'failed'


# --- running -------------------------------------------------------------------------------------

def test_job_shows_progress_and_result(project):
    gate = Gate(Counts(5))
    project.actions.add_core('t.gate', gate)
    job = project.actions.start('t.gate', user_id='bob', origin={'tab': 1})
    assert gate.entered.acquire(timeout=WAIT)
    view = job_view(job)
    assert view['status'] == RUNNING and view['user_id'] == 'bob' and view['origin'] == {'tab': 1}
    assert (view['step'], view['total']) == ('working', 10)
    _until(lambda: job_view(job)['done'] == 3)
    gate.open()
    assert job.wait(WAIT)
    view = job_view(job)
    assert view['status'] == DONE and view['result_kind'] == 'counts'
    assert job.job.result == Counts(5)


def test_quick_jobs_stay_off_the_task_list(project, monkeypatch):
    project.actions.add_core('t.quick', lambda ctx: Done())
    project.actions.start('t.quick').wait(WAIT)
    assert project.get_task_states() == []
    monkeypatch.setattr(action_job, 'LIST_AFTER', 0.05)
    gate = Gate()
    project.actions.add_core('t.long', gate)
    job = project.actions.start('t.long')
    _until(project.get_task_states)
    gate.open()
    job.wait(WAIT)
    assert [s.finished for s in project.get_task_states()] == [True]   # its result waits there
    project.actions.taken(job)
    assert project.get_task_states() == []


def test_unique_action_shares_the_running_job(project):
    gate = Gate(Done())
    project.actions.add_core('t.unique', gate, unique=True)
    ctx = lambda n: ActionContext(ui_inputs={'n': n})   # noqa: E731
    a, b, c = (project.actions.start('t.unique', ctx(n)) for n in (1, 1, 2))
    assert a is b and c is not a
    gate.open()
    for job in (a, c):
        job.wait(WAIT)
    d = project.actions.start('t.unique', ctx(1))   # nothing says the result is still valid
    assert d is not a
    d.wait(WAIT)
    assert gate.runs == 3


def test_versioned_result_is_reused_until_the_version_moves(project):
    version, runs = [1], []
    project.actions.add_core('t.count', lambda ctx: runs.append(1) or Counts(len(runs)), unique=True,
                             version=lambda p: version[0])
    assert [project.actions.run('t.count').result.values for _ in range(3)] == [1, 1, 1]
    version[0] = 2
    assert project.actions.run('t.count').result.values == 2


def test_counts_follow_data_db(project):
    assert project.actions.run('count.levels').result.values['files'] == 0
    project.import_folder(str(IMAGES)).wait()
    n = project.actions.run('count.levels').result.values['files']
    assert n > 0
    project.delete_files([project.get_files()[0].id])
    assert project.actions.run('count.levels').result.values['files'] == n - 1
    project.undo()
    assert project.actions.run('count.levels').result.values['files'] == n


def test_exclusive_group_refuses_a_second_action(project):
    gate = Gate(Done())
    project.actions.add_core('t.a', gate, exclusive='data')
    job = project.actions.start('t.a')
    with pytest.raises(ActionBusy) as busy:
        project.run_data_action('vacuum')
    assert busy.value.job is job
    gate.open()
    job.wait(WAIT)
    assert project.run_data_action('vacuum') == {'count': 0, 'reload': False}


def test_stop_ends_the_job_and_its_waiters(project):
    gate = Gate()
    project.actions.add_core('t.gate', gate)
    job = project.actions.start('t.gate')
    assert gate.entered.acquire(timeout=WAIT)
    raised = []

    def wait():
        try:
            project.actions.wait(job)
        except JobCancelled:
            raised.append(1)
    waiter = threading.Thread(target=wait)
    waiter.start()
    assert project.stop_task(job.id)
    waiter.join(WAIT)
    assert raised == [1] and job_status(job) == CANCELLED
    assert job.job.progress.steps()[0]['status'] == 'cancelled'


def test_unstoppable_action(project):
    gate = Gate(Done())
    project.actions.add_core('t.gate', gate, stoppable=False)
    job = project.actions.start('t.gate')
    assert gate.entered.acquire(timeout=WAIT)
    assert not project.stop_task(job.id)
    gate.open()
    assert job.wait(WAIT) and job_status(job) == DONE


def test_error_reaches_the_caller_and_the_job(project):
    def fail(ctx):
        ctx.progress.step('a')
        raise ActionError('not possible', name='Nope')
    project.actions.add_core('t.fail', fail)
    with pytest.raises(ActionError, match='not possible'):
        project.actions.run('t.fail')
    job = project.actions.start('t.fail')
    job.wait(WAIT)
    view = job_view(job)
    assert view['status'] == FAILED and view['error'] == {'name': 'Nope', 'message': 'not possible'}
    assert view['steps'][0]['status'] == 'failed'


def test_task_run_inside_an_action_is_the_same_job(project):
    iface = project.make_plugin_interface('plugin')
    inside, go = threading.Event(), threading.Event()

    class Work(Task):
        def start(self):
            self.name = 'work'
            self.set_total(4)
            self.advance(2)
            inside.set()
            go.wait(WAIT)
            return 'made'

    def act(context: ActionContext):
        return iface.run_task(Work())
    iface.register_action(act)
    job = project.actions.start('plugin.act')
    assert inside.wait(WAIT)
    assert (job.state.total, job.state.done) == (4, 2)
    assert [t.id for t in project.actions.jobs()] == [job.id]
    go.set()
    assert project.actions.wait(job).result == Value('made')


def test_action_that_makes_a_queued_task(project):
    iface = project.make_plugin_interface('plugin')
    prop = iface.add_property('label', 'text', 'id')
    before = len(project.get_commits())

    class Work(Task):
        def start(self):
            iface.add_property('a', 'text', 'id')
            iface.add_property('b', 'text', 'id')

    def act(context: ActionContext, n: int = 0):
        return Work() if n else None
    iface.register_action(act, run='queued', unique=True, makes_task=True)
    job = project.actions.start('plugin.act', ActionContext(ui_inputs={'n': 1}))
    assert job.job.queued and job.owner == 'plugin'
    job.wait(WAIT)
    commits = project.get_commits()
    assert prop and len(commits) == before + 2 and len({c.group_id for c in commits if c.id > before}) <= 2
    # nothing to do: said at once
    assert not project.actions.start('plugin.act').job.queued


def test_connections_of_a_job_close_with_its_thread(project):
    kept = lambda: len(project.conns._data._all) + len(project.conns.project._all)   # noqa: E731
    for _ in range(3):
        project.actions.run('count.levels')
    before = kept()
    for i in range(10):
        project.actions.run('count.tags', ActionContext(ui_inputs={'property_id': i, 'level': 'instance'}))
    _until(lambda: kept() <= before)


def test_close_waits_for_a_write_that_cannot_stop(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    entered, ended = threading.Event(), []

    def write(ctx):
        entered.set()
        time.sleep(0.3)
        p.set_name('written')
        ended.append(1)
    p.actions.add_core('t.write', write, stoppable=False)
    p.actions.start('t.write')
    entered.wait(WAIT)
    p.close()
    assert ended == [1]


# --- results -------------------------------------------------------------------------------------

def test_hook_refuses_a_result_it_cannot_use(project):
    iface = project.make_plugin_interface('plugin')

    def group(context: ActionContext) -> MapCreated:
        return MapCreated(1)
    with pytest.raises(ValueError):
        iface.register_action(group, ['group'])

    def ok(context: ActionContext) -> Clusters:
        return Clusters([])
    assert iface.register_action(ok, ['group']).results == ['clusters']


def test_old_and_typed_results_are_the_same_for_both_routes(project, client):
    project.import_folder(str(IMAGES)).wait()
    iface = project.make_plugin_interface('plugin')
    files = iface.list_files()[:2]
    ids, hashes = [f['file_id'] for f in files], [f['sha1'] for f in files]
    scores = ScoreList(min=0, max=1, values=[0.9, 0.5])

    def old_group(context: ActionContext) -> ActionResult:
        return ActionResult(groups=[Group(sha1s=hashes, score=Score(1.0, 0, 1))])

    def new_group(context: ActionContext) -> Clusters:
        return Clusters([Group(content_ids=ids, score=Score(1.0, 0, 1))])

    def old_similar(context: ActionContext) -> ActionResult:
        return ActionResult(groups=[Group(sha1s=[*hashes, 'f' * 40],
                                          scores=ScoreList(min=0, max=1, values=[0.9, 0.5, 0.1]))])

    def new_similar(context: ActionContext) -> Ranking:
        return Ranking(ids, scores)
    for fn, hook in ((old_group, 'group'), (new_group, 'group'), (old_similar, 'similar'), (new_similar, 'similar')):
        iface.register_action(fn, [hook])

    def legacy(name):
        r = client.post('/projects/p/action_execute', json={'function': f'plugin.{name}'})
        assert r.status_code == 200, r.text
        return r.json()

    def job(name):
        r = client.post('/projects/p/jobs', json={'action': f'plugin.{name}', 'wait_ms': 5000})
        assert r.status_code == 200, r.text
        return r.json()['result']
    assert legacy('old_group') == legacy('new_group')
    assert legacy('new_group')['groups'][0]['content_ids'] == ids
    assert legacy('old_similar') == legacy('new_similar')
    assert job('old_group') == job('new_group') and job('new_group')['kind'] == 'clusters'
    assert job('old_similar') == job('new_similar')
    assert job('new_similar')['ids'] == ids and job('new_similar')['scores']['values'] == [0.9, 0.5]


def test_legacy_route_errors_stops_and_queued(project, client):
    iface = project.make_plugin_interface('plugin')
    gate = Gate()

    def fail(context: ActionContext):
        raise ActionError('no data', name='NoData')

    def wait(context: ActionContext):
        return gate(context)

    class Work(Task):
        def start(self):
            pass

    def work(context: ActionContext):
        return Work()
    iface.register_action(fail)
    iface.register_action(wait)
    iface.register_action(work, run='queued', makes_task=True)

    def call(name):
        return client.post('/projects/p/action_execute', json={'function': f'plugin.{name}'})
    notif = call('fail').json()['notifs'][0]
    assert (notif['type'], notif['name'], notif['message']) == ('error', 'NoData', 'no data')
    assert call('work').json()['task_id'] == 'Work#1'
    assert call('unknown').status_code == 404 and call('x').status_code == 404

    got = []
    caller = threading.Thread(target=lambda: got.append(call('wait').json()))
    caller.start()
    assert gate.entered.acquire(timeout=WAIT)
    job = next(t for t in project.actions.jobs() if t.job.action == 'plugin.wait')
    assert client.post('/projects/p/task/stop', json={'id': job.id}).status_code == 200
    caller.join(WAIT)
    assert got[0]['notifs'][0]['name'] == 'Stopped'


# --- routes --------------------------------------------------------------------------------------

def test_a_job_is_found_again_after_a_reload(project, client):
    gate = Gate(Counts({1: 2}))
    project.actions.add_core('t.gate', gate)
    r = client.post('/projects/p/jobs?user_id=bob', json={'action': 't.gate', 'origin': {'tab': 'x'}})
    assert r.status_code == 200 and r.json()['result'] is None
    job_id = r.json()['job']['id']
    url = f'/projects/p/jobs/{quote(job_id, safe="")}'

    # the page that asked is gone: another one finds the job, then its result
    listed = client.get('/projects/p/jobs').json()
    assert [(j['id'], j['status'], j['origin'], j['user_id']) for j in listed] == [
        (job_id, RUNNING, {'tab': 'x'}, 'bob')]
    assert client.get(f'{url}/result').status_code == 409
    assert client.delete(url).status_code == 409
    panel = {a['id']: a for a in client.get('/projects/p/panel').json()}
    assert panel['t.gate']['jobs'] == [job_id] and 'import.folder' not in panel
    gate.open()
    project.actions.job(job_id).wait(WAIT)
    assert client.get(url).json()['result_kind'] == 'counts'
    for _ in range(2):   # reading it twice is fine, it is kept until deleted
        assert client.get(f'{url}/result').json() == {'kind': 'counts', 'values': {'1': 2}}
    assert client.delete(url).status_code == 200
    assert client.get('/projects/p/jobs').json() == []


def test_result_is_kept_when_the_client_of_the_old_route_left(project, client, monkeypatch):
    iface = project.make_plugin_interface('plugin')

    def group(context: ActionContext) -> Clusters:
        time.sleep(0.1)
        return Clusters([])
    iface.register_action(group, ['group'])
    monkeypatch.setattr(action_job, 'LIST_AFTER', 0.01)
    monkeypatch.setattr(project_routes, 'client_left', lambda request: True)
    client.post('/projects/p/action_execute', json={'function': 'plugin.group'})
    [job] = client.get('/projects/p/jobs').json()
    assert job['status'] == DONE and job['result_kind'] == 'clusters'


def test_dismissed_job_keeps_its_result_for_who_waits(project, client):
    project.actions.add_core('t.count', lambda ctx: Counts(1))
    job = project.actions.start('t.count')
    job.wait(WAIT)
    job.show()
    assert client.post('/projects/p/tasks/dismiss_finished').status_code == 200
    url = f'/projects/p/jobs/{quote(job.id, safe="")}'
    assert client.get('/projects/p/jobs').json() == []
    assert client.get(f'{url}/result').json() == {'kind': 'counts', 'values': 1}


def test_job_route_refusals(project, client):
    gate = Gate(Done())
    project.actions.add_core('t.gate', gate, exclusive='data', stoppable=False)

    def start(action):
        return client.post('/projects/p/jobs', json={'action': action}).status_code
    assert start('unknown') == 404 and start('import.folder') == 404
    assert client.get('/projects/p/jobs/none').status_code == 404
    r = client.post('/projects/p/jobs', json={'action': 't.gate'})
    job_id = r.json()['job']['id']
    assert start('data.vacuum') == 409
    assert client.post('/projects/p/data/action', json={'kind': 'vacuum'}).status_code == 409
    assert client.post(f'/projects/p/jobs/{quote(job_id, safe="")}/stop').status_code == 409
    assert client.post('/projects/p/task/stop', json={'id': job_id}).status_code == 409
    gate.open()
    project.actions.job(job_id).wait(WAIT)


def test_data_action_progress_after_its_end(project, client):
    r = client.post('/projects/p/data/action', json={'kind': 'integrity'})
    assert r.json() == {'count': 0, 'reload': False, 'problems': []}
    snap = client.get('/projects/p/data/action_progress').json()
    assert snap['status'] == 'done' and snap['kind'] == 'integrity' and snap['result'] == r.json()


def test_stopped_export_leaves_nothing(project):
    from panoptic.core.task.task import TaskCancelled
    project.import_folder(str(IMAGES)).wait()
    calls = []

    def check():
        calls.append(1)
        if len(calls) > 3:
            raise TaskCancelled()
    with pytest.raises(TaskCancelled):
        project.exporter.export_data(path=str(project.folder), name='x', copy_images=True, level='file',
                                     progress=ProgressReporter(check=check))
    assert not (project.folder / 'exports' / 'x').exists()
