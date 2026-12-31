import pytest

from panoptic import config
from panoptic.core.project.project import Project, create_project


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Tests never read the user's ~/.panoptic/panoptic_config.toml nor share a loaded config."""
    monkeypatch.setattr(config, 'DEFAULT_CONFIG', str(tmp_path / 'no_default' / 'panoptic_config.toml'))
    monkeypatch.delenv('PANOPTIC_CONFIG', raising=False)
    config.set_config(None)
    yield
    config.set_config(None)


@pytest.fixture
def project(tmp_path):
    """A new project, open."""
    create_project(tmp_path / 'proj', 'Test')
    with Project(tmp_path / 'proj') as p:
        yield p
