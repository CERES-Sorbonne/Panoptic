"""The live test environment: a real backend, a project of its own per test, clients that follow it.

    cd panoptic_back/test
    ../.venv/bin/python -m pytest live                  every live test
    ../.venv/bin/python -m pytest live -k undo          some of them
    PANOPTIC_LIVE_SEED=7 ../.venv/bin/python -m pytest live/test_random_edits.py     replay a random run

One server process runs for the whole session, on a free port, with its own HOME and database:
the user's projects and running Panoptic are never touched. See README.md for the fixtures.
"""
from __future__ import annotations

import itertools
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from live_client import LiveClient, RecordingApi, assert_synced
from server_harness import SAMPLE_IMAGES, ServerProcess

WRITER = Path(__file__).with_name('outside_writer.py')
_ids = itertools.count(1)
#: seconds after which a project nobody is on closes: long enough for a client that comes back
IDLE_CLOSE = 3


@pytest.fixture(autouse=True)
def isolated_config():
    """Override test/conftest.py's fixture: this suite never imports panoptic in-process."""
    yield


@pytest.fixture(scope='session')
def server(tmp_path_factory):
    process = ServerProcess(tmp_path_factory.mktemp('live'), cmd_template='{python} -m panoptic.cli --db {db}',
                            env={'PANOPTIC_IDLE_CLOSE': str(IDLE_CLOSE)})
    process.start()
    yield process
    process.stop()


@pytest.fixture(autouse=True)
def no_server_error(server):
    """A test fails when the backend logged an error or a traceback meanwhile, even if every
    answer looked right."""
    start = server.log_path.stat().st_size
    yield
    with open(server.log_path, 'rb') as f:
        f.seek(start)
        log = f.read().decode(errors='replace')
    bad = [line for line in log.splitlines() if ' ERROR ' in line or line.startswith('Traceback')]
    assert not bad, 'the backend logged errors:\n' + log[-6000:]


@pytest.fixture
def new_client(server):
    """`new_client(user_id='default', name=None)`: a connected client, closed after the test.
    `new_client.clients`: all of them."""
    clients = []

    def make(user_id: str = 'default', name: str | None = None) -> LiveClient:
        client = LiveClient(server.url, f'{name or user_id}-{next(_ids)}', user_id)
        clients.append(client)
        return client.connect()
    make.clients = clients
    yield make
    for client in clients:
        client.close()


@pytest.fixture
def images(tmp_path) -> Path:
    """A folder of 5 images: one at the root, two in `a`, two in `a/b` (one a copy of the root's)."""
    root = tmp_path / 'images'
    for rel, source in (('one.png', 'number_1.png'), ('a/two.png', '2-3/number_2.png'),
                        ('a/three.png', '2-3/number_3.png'), ('a/b/four.png', '4-6/number_4.png'),
                        ('a/b/copy.png', 'number_1.png')):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SAMPLE_IMAGES / source, root / rel)
    return root


@pytest.fixture
def project(server, new_client, images, tmp_path) -> str:
    """The id of a new open project holding `images`, with one instance per file content."""
    admin = new_client(name='admin')
    path = tmp_path / 'project'
    pid = admin.post('/create_project', {'name': f'live {next(_ids)}', 'path': str(path)}, project=False)['id']
    admin.api.project_id = pid
    admin.follow_job('import.folder', path=str(images))
    admin.reload()
    admin.new_instances(*sorted(admin.replica.files))
    yield pid
    admin.post('/close', {'id': pid}, project=False)


@pytest.fixture
def project_path(project, tmp_path) -> Path:
    return tmp_path / 'project'


@pytest.fixture
def users(server):
    """`users(name)`: the id of a new user."""
    api = RecordingApi(server.url, None)

    def make(name: str) -> str:
        return api.post('/users', json={'name': f'{name} {next(_ids)}'}).json()['id']
    yield make
    api.close()


@pytest.fixture
def alice(new_client, users, project) -> LiveClient:
    return new_client(users('alice'), 'alice').open(project)


@pytest.fixture
def bob(new_client, users, project) -> LiveClient:
    """Another user on the same project."""
    return new_client(users('bob'), 'bob').open(project)


@pytest.fixture
def synced(server, project):
    """`synced(alice, bob)`: they followed the events and show what a fresh load reads (returned)."""
    observer = RecordingApi(server.url, None)
    observer.project_id = project
    yield lambda *clients: assert_synced(observer, *clients)
    observer.close()


@pytest.fixture
def outside(project_path):
    """`outside(action, **args)`: write the project's files from another process, as a plugin or a
    script does (`outside_writer.py`). Returns what the action prints."""
    def run(action: str, **args):
        done = subprocess.run([sys.executable, str(WRITER), str(project_path), action, json.dumps(args)],
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    return run
