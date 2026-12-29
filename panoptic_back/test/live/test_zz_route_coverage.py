"""Every route that writes, and every action of the backend, is called by the live suite. Runs last
(the file name), and only counts when the whole suite ran."""
import pytest

from live_client import ACTIONS, uncalled

#: write routes the suite does not call, and why
NOT_LIVE = {
    ('POST', '/plugins'): 'installs packages in the environment',
    ('POST', '/plugin/update'): 'installs packages in the environment',
    ('DELETE', '/plugins/{plugin_id}'): 'needs an installed plugin',
    ('POST', '/projects/{project_id}/plugin/stop'): 'needs an installed plugin',
    ('POST', '/projects/{project_id}/plugin/start'): 'needs an installed plugin',
    ('POST', '/projects/{project_id}/plugin_params'): 'needs an installed plugin',
    ('POST', '/convert_project'): 'needs a project of an older version (test_conversion.py)',
    ('POST', '/legacy/migrate'): 'needs a 0.x project (panoptic/migration/tests)',
    ('POST', '/legacy/dismiss'): 'needs a 0.x project (panoptic/migration/tests)',
}


@pytest.fixture
def whole_suite(request):
    ran = {item.path.name for item in request.session.items}
    here = {p.name for p in request.path.parent.glob('test_*.py')}
    if ran & here != here:
        pytest.skip('only part of the live suite was selected')


def test_every_write_route_is_called(whole_suite, alice):
    paths = alice.get('/openapi.json', project=False)['paths']
    writes = {(m.upper(), p) for p, methods in paths.items() for m in methods
              if m in ('post', 'put', 'delete', 'patch')}
    assert not NOT_LIVE.keys() - writes, 'routes that no longer exist'
    missing = uncalled(writes - NOT_LIVE.keys())
    assert not missing, f'write routes no live test calls: {sorted(missing)}'


def test_every_action_is_started(whole_suite, alice):
    missing = {a['id'] for a in alice.get('/panel')} - ACTIONS
    assert not missing, f'actions no live test starts: {sorted(missing)}'
