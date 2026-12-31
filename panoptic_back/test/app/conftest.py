import pytest

from app.client import Client
from server_harness import ServerProcess, make_fixture_images


@pytest.fixture(scope='session')
def server(tmp_path_factory):
    server = ServerProcess(tmp_path_factory.mktemp('server'))
    server.start()
    yield server
    server.stop()


@pytest.fixture(scope='session')
def images(tmp_path_factory):
    folder = tmp_path_factory.mktemp('images') / 'set'
    return folder, make_fixture_images(folder)


@pytest.fixture
def empty(server, tmp_path):
    """A client in a new project."""
    client = Client(server.url)
    start = len(server.log_path.read_text(errors='replace'))
    client.api.project_id = client.post('/create_project', {'name': 'Test', 'folder': str(tmp_path / 'project')},
                                        project=False)['id']
    client.folder = tmp_path / 'project'
    yield client
    log = server.log_path.read_text(errors='replace')[start:]
    assert 'Traceback' not in log, log[-6000:]


@pytest.fixture
def client(empty, images):
    """The same, with images."""
    empty.run('import.folder', {'path': str(images[0])})
    return empty
