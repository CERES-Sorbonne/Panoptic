import io
import json
import subprocess
import sys
import zipfile
from importlib import metadata

import pytest
import requests

from panoptic.core.plugin import plugin_installer
from panoptic.core.plugin.plugin_installer import CudaTorchUpgradeError, PluginInstaller

UV = '/opt/uv'


@pytest.fixture
def env(monkeypatch):
    """Fake the installed torch and the uv lookup."""
    state = {'torch': None, 'uv': UV}

    def version(name):
        if name == 'torch' and state['torch']:
            return state['torch']
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(plugin_installer.metadata, 'version', version)
    monkeypatch.setattr(PluginInstaller, '_find_uv', staticmethod(lambda: state['uv']))
    monkeypatch.setattr(PluginInstaller, '_pip_install_cmd', classmethod(lambda cls: ['pip', 'install']))
    return state


def test_cuda_torch_upgrades_through_uv_torch_backend(env):
    env['torch'] = '2.5.1+cu118'
    assert PluginInstaller._pip_upgrade_cmd('panopticml', 'panopticml>=1') == [
        UV, 'pip', 'install', '--python', sys.executable,
        '--upgrade-package', 'panopticml', '--torch-backend=auto', 'panopticml>=1']


@pytest.mark.parametrize('torch', [None, '2.6.0', '2.6.0+cpu'])
def test_non_cuda_torch_keeps_pip(env, torch):
    env['torch'] = torch
    assert PluginInstaller._pip_upgrade_cmd('panopticml', 'panopticml>=1') == [
        'pip', 'install', '-U', 'panopticml>=1']


def _pip_would_install(monkeypatch, *names):
    report = {'install': [{'metadata': {'name': n, 'version': '9'}} for n in names]}
    monkeypatch.setattr(plugin_installer.subprocess, 'run',
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps(report), b''))


def test_cuda_torch_without_uv_keeps_pip_when_torch_stays(env, monkeypatch):
    env['torch'], env['uv'] = '2.5.1+cu118', None
    _pip_would_install(monkeypatch, 'panopticml', 'faiss-cpu')
    assert PluginInstaller._pip_upgrade_cmd('panopticml', 'panopticml>=1') == [
        'pip', 'install', '-U', 'panopticml>=1']


@pytest.mark.parametrize('replaced', ['torch', 'TorchVision'])
def test_cuda_torch_without_uv_refuses_replacing_torch(env, monkeypatch, replaced):
    env['torch'], env['uv'] = '2.5.1+cu118', None
    _pip_would_install(monkeypatch, 'panopticml', replaced)
    with pytest.raises(CudaTorchUpgradeError) as e:
        PluginInstaller._pip_upgrade_cmd('panopticml', 'panopticml>=1')
    assert e.value.torch == '2.5.1+cu118'


# ---------------------------------------------------------------------------
# Install from git
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('url, expected', [
    ('https://github.com/owner/repo', 'https://github.com/owner/repo/archive/HEAD.zip'),
    ('https://github.com/owner/repo.git', 'https://github.com/owner/repo/archive/HEAD.zip'),
    ('https://www.github.com/owner/repo/', 'https://github.com/owner/repo/archive/HEAD.zip'),
    ('github.com/owner/repo', 'https://github.com/owner/repo/archive/HEAD.zip'),
    ('git@github.com:owner/repo.git', 'https://github.com/owner/repo/archive/HEAD.zip'),
    ('https://github.com/owner/repo.github', 'https://github.com/owner/repo.github/archive/HEAD.zip'),
    ('https://gitlab.com/group/sub/repo', 'https://gitlab.com/group/sub/repo/-/archive/HEAD/archive.zip'),
    ('https://bitbucket.org/owner/repo', 'https://bitbucket.org/owner/repo/get/HEAD.zip'),
])
def test_git_archive_is_the_default_branch(url, expected):
    assert PluginInstaller._zip_url(url) == expected


@pytest.mark.parametrize('url', ['https://example.org/a/b', 'https://github.com.example.org/a/b',
                                 'https://github.com/owner', ''])
def test_git_url_refused(url):
    with pytest.raises(ValueError):
        PluginInstaller._zip_url(url)


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


@pytest.fixture
def git(tmp_path, monkeypatch):
    """An installer whose downloads answer `state['status']` and `state['body']`."""
    state = {'status': 200, 'body': b'', 'pip': []}

    def get(url, **kw):
        if isinstance(state['body'], Exception):
            raise state['body']
        r = requests.Response()
        r.status_code, r.raw, r.url = state['status'], io.BytesIO(state['body']), url
        return r

    monkeypatch.setattr(plugin_installer.requests, 'get', get)
    monkeypatch.setattr(PluginInstaller, '_pip_install_cmd', classmethod(lambda cls: ['pip', 'install']))
    monkeypatch.setattr(PluginInstaller, '_install', staticmethod(lambda cmd, what: state['pip'].append(cmd)))
    state['installer'] = PluginInstaller(tmp_path / 'home' / 'plugins')
    return state


URL = 'https://github.com/owner/repo'


def _files(folder):
    return {str(p.relative_to(folder)): p.read_text() for p in folder.rglob('*') if p.is_file()}


def test_git_install_and_update(git):
    plugins = git['installer'].plugins_dir
    # the repository holds a folder named as the archive's own top folder
    git['body'] = _zip({'repo-abc/__init__.py': 'v1', 'repo-abc/old.py': '', 'repo-abc/repo-abc/x.py': 'x',
                        'repo-abc/requirements.txt': 'numpy'})
    path = git['installer'].install_from_git(URL, name='My plugin')
    assert path == str(plugins / 'My plugin')
    assert _files(plugins / 'My plugin') == {'__init__.py': 'v1', 'old.py': '', 'repo-abc/x.py': 'x',
                                             'requirements.txt': 'numpy'}
    assert git['pip'] == [['pip', 'install', '-r', str(plugins / 'My plugin' / 'requirements.txt')]]
    git['body'] = _zip({'repo-def/__init__.py': 'v2'})
    git['installer'].install_from_git(URL, name='My plugin')
    assert _files(plugins) == {'My plugin/__init__.py': 'v2'}   # nothing else left behind


@pytest.mark.parametrize('status, body, message', [
    (404, b'', 'not found, or private'),
    (500, b'', 'Could not download'),
    (200, b'<html>sign in</html>', 'not a zip archive'),
    (200, _zip({'repo-abc/README.md': ''}), 'not a plugin'),
    (200, requests.ConnectionError('no network'), 'no network'),
])
def test_failed_git_update_keeps_the_plugin(git, status, body, message):
    git['body'] = _zip({'repo-abc/__init__.py': 'v1'})
    git['installer'].install_from_git(URL)
    git.update(status=status, body=body)
    with pytest.raises(ValueError, match=message):
        git['installer'].install_from_git(URL)
    assert _files(git['installer'].plugins_dir) == {'repo/__init__.py': 'v1'}


def test_failed_requirements_put_the_old_version_back(git, monkeypatch):
    git['body'] = _zip({'repo-abc/__init__.py': 'v1'})
    git['installer'].install_from_git(URL)

    def fail(cmd, what):
        raise ValueError(f'Could not install {what}')
    monkeypatch.setattr(PluginInstaller, '_install', staticmethod(fail))
    git['body'] = _zip({'repo-def/__init__.py': 'v2', 'repo-def/requirements.txt': 'nope'})
    with pytest.raises(ValueError, match='repo/requirements.txt'):
        git['installer'].install_from_git(URL)
    assert _files(git['installer'].plugins_dir) == {'repo/__init__.py': 'v1'}


@pytest.mark.parametrize('name', ['..', '.', '../other', 'a/b', '..\\other', '{home}/other'])
def test_git_plugin_name_stays_in_the_plugins_folder(git, name):
    other = git['installer'].plugins_dir.parent / 'other'
    other.mkdir()
    (other / 'keep.txt').write_text('')
    git['body'] = _zip({'repo-abc/__init__.py': ''})
    with pytest.raises(ValueError, match='Invalid plugin name'):
        git['installer'].install_from_git(URL, name=name.replace('{home}', str(other.parent)))
    assert (other / 'keep.txt').exists() and git['installer'].plugins_dir.exists()


def test_git_archive_cannot_write_outside(git, tmp_path):
    git['body'] = _zip({'repo-abc/__init__.py': '', 'repo-abc/../../../../evil.py': '', '/evil.py': ''})
    try:
        git['installer'].install_from_git(URL)
    except ValueError:
        pass
    outside = [p for p in tmp_path.rglob('evil.py') if git['installer'].plugins_dir not in p.parents]
    assert outside == []


def test_a_failed_install_gives_the_end_of_its_output(capsys):
    script = "print('first'); [print('line', i) for i in range(40)]; print('no such package'); raise SystemExit(3)"
    with pytest.raises(ValueError) as e:
        PluginInstaller._install([sys.executable, '-c', script], 'panopticml==999')
    assert 'panopticml==999' in str(e.value) and str(e.value).endswith('no such package')
    assert 'first' not in str(e.value) and 'first' in capsys.readouterr().err
    PluginInstaller._install([sys.executable, '-c', 'print(1)'], 'ok')
