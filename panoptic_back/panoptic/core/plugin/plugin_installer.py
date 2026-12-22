import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import deque
from importlib import metadata, util
from pathlib import Path
from urllib.parse import urlsplit

import requests

from panoptic.core.databases.panoptic.models import PluginKey


SOURCE_PIP  = 'pip'
SOURCE_GIT  = 'git'
SOURCE_PATH = 'path'

# Minimum versions for known pip plugins that work with this panoptic.
# A pre-release bound also lets pip pick pre-releases, which it skips otherwise.
PIP_MIN_VERSIONS = {'panopticml': '1.0.0rc2'}

# Address of the default branch's zip, after the repository's own. Every host reads HEAD as it.
GIT_ARCHIVES = {
    'github.com': '/archive/HEAD.zip',
    'gitlab.com': '/-/archive/HEAD/archive.zip',
    'bitbucket.org': '/get/HEAD.zip',
}
ERROR_LINES = 15        # lines of the installer's output given with an error
DOWNLOAD_TIMEOUT = 30   # seconds without an answer or a new byte


class CudaTorchUpgradeError(ValueError):
    """The upgrade needs a new torch, and pip alone would replace the CUDA one with PyPI's."""

    def __init__(self, torch: str):
        self.torch = torch
        super().__init__(
            f"This update needs a newer torch than the installed CUDA build ({torch}), and pip "
            f"would replace it with a CPU-only one. Upgrade torch and torchvision with CUDA "
            f"yourself (https://pytorch.org/get-started/locally/), then update the plugin again.")


def torch_version() -> str | None:
    # read from the metadata: importing torch would load (and lock, on Windows) its DLLs
    try:
        return metadata.version('torch')
    except metadata.PackageNotFoundError:
        return None


class PluginInstaller:
    """Handles filesystem operations for plugin install, reinstall, and removal.

    All methods are sync blocking subprocess calls — acceptable because plugin
    operations are explicit admin actions, never called during request handling.
    """

    def __init__(self, plugins_dir: Path):
        self.plugins_dir = Path(plugins_dir)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Install
    # ------------------------------------------------------------------

    def install_from_pip(self, source: str) -> str:
        """pip install -U <source>, return the resolved install_path.

        source is a requirement: a package name, optionally pinned (panopticml==1.0.0rc6).
        """
        source = source.strip()
        match = re.match(r'[A-Za-z0-9][A-Za-z0-9._-]*', source)
        if not match:
            raise ValueError(f"Invalid pip requirement {source!r}")
        name = match.group()
        min_version = PIP_MIN_VERSIONS.get(name)
        requirement = f'{name}>={min_version}' if min_version and source == name else source
        self._install(self._pip_upgrade_cmd(name, requirement), source)
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError as e:
            raise ValueError(f"{source!r} does not install a package named {name!r}") from e
        return str(Path(str(dist.locate_file(''))) / name)

    def install_from_git(self, url: str, name: str = None) -> str:
        """Install the default branch of a GitHub/GitLab/Bitbucket repository, with its
        requirements.txt. The files already installed are replaced only once the new ones are
        there, and put back when the requirements do not install."""
        plugin_name = name or url.strip().rstrip('/').split('/')[-1].removesuffix('.git')
        if plugin_name in ('', '.', '..') or '/' in plugin_name or '\\' in plugin_name:
            raise ValueError(f"Invalid plugin name {plugin_name!r}: it is used as a folder name")
        install_path = self.plugins_dir / plugin_name
        zip_url = self._zip_url(url)

        # next to the plugins, so the folders are moved and not copied
        with tempfile.TemporaryDirectory(dir=self.plugins_dir, prefix='.install-',
                                         ignore_cleanup_errors=True) as tmp:
            zip_path = Path(tmp) / 'repo.zip'
            self._download(zip_url, zip_path, url)
            root = self._extract(zip_path, Path(tmp) / 'repo', url)

            old = Path(tmp) / 'old'
            replaced = install_path.exists()
            if replaced:
                shutil.move(str(install_path), str(old))
            try:
                shutil.move(str(root), str(install_path))
                self._install_requirements(install_path)
            except BaseException:
                shutil.rmtree(install_path, ignore_errors=True)
                if replaced:
                    shutil.move(str(old), str(install_path))
                raise
        return str(install_path)

    @staticmethod
    def _download(zip_url: str, dest: Path, repo_url: str) -> None:
        """Save the archive of `repo_url`. Raises ValueError with the reason when it cannot."""
        try:
            with requests.get(zip_url, stream=True, timeout=DOWNLOAD_TIMEOUT) as response:
                if response.status_code in (401, 403, 404):
                    raise ValueError(f"Repository {repo_url} not found, or private "
                                     f"(HTTP {response.status_code})")
                response.raise_for_status()
                with open(dest, 'wb') as f:
                    for chunk in response.iter_content(1 << 16):
                        f.write(chunk)
        except requests.RequestException as e:
            raise ValueError(f"Could not download {repo_url}: {e}") from e

    @staticmethod
    def _extract(zip_path: Path, dest: Path, repo_url: str) -> Path:
        """Extract the archive into `dest` and return the one folder it holds, the repository.
        `extractall` keeps every entry inside `dest`, whatever its name."""
        try:
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(dest)
        except zipfile.BadZipFile as e:
            raise ValueError(f"The answer of {repo_url} is not a zip archive: is it a public "
                             f"repository?") from e
        items = list(dest.iterdir())
        root = items[0] if len(items) == 1 and items[0].is_dir() else dest
        if not (root / '__init__.py').is_file():
            raise ValueError(f"{repo_url} is not a plugin: no __init__.py at its root")
        return root

    def install_from_path(self, path: str) -> str:
        """Install requirements.txt for a local plugin directory."""
        p = Path(path)
        if not (p / '__init__.py').exists():
            raise ValueError(f"No __init__.py found at {p} — not a valid plugin directory")
        self._install_requirements(p)
        return str(p)

    # ------------------------------------------------------------------
    # Reinstall
    # ------------------------------------------------------------------

    def reinstall(self, plugin: PluginKey) -> str:
        """Re-run the appropriate install for a registered plugin."""
        if plugin.source_type == SOURCE_PIP:
            return self.install_from_pip(plugin.source_path)
        if plugin.source_type == SOURCE_GIT:
            return self.install_from_git(plugin.source_path, name=plugin.id)
        if plugin.source_type == SOURCE_PATH:
            return self.install_from_path(plugin.source_path)
        raise ValueError(f"Unknown source_type {plugin.source_type!r}")

    # ------------------------------------------------------------------
    # Remove
    # ------------------------------------------------------------------

    def uninstall_files(self, plugin: PluginKey) -> None:
        """Remove cloned git directories. pip installs are left in the Python env."""
        if plugin.source_type == SOURCE_GIT:
            p = Path(plugin.install_path)
            if p.exists():
                shutil.rmtree(p)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _install_requirements(self, plugin_dir: Path) -> None:
        req = plugin_dir / 'requirements.txt'
        if req.exists():
            self._install(self._pip_install_cmd() + ['-r', str(req)], f'{plugin_dir.name}/requirements.txt')

    @staticmethod
    def _install(cmd: list[str], what: str) -> None:
        """Run an install command, its output shown as it comes. Raises ValueError with the last
        lines of the output when it fails."""
        last: deque[str] = deque(maxlen=ERROR_LINES)
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              encoding='utf-8', errors='replace') as process:
            for line in process.stdout:
                sys.stderr.write(line)
                if line.strip():
                    last.append(line.rstrip())
        if process.returncode:
            raise ValueError(f"Could not install {what}:\n" + '\n'.join(last))

    @classmethod
    def _pip_upgrade_cmd(cls, name: str, requirement: str) -> list[str]:
        """Upgrade `name` only; its dependencies move only when they no longer fit.

        A CUDA torch must stay CUDA if the upgrade has to replace it, but pip only sees
        PyPI, whose Windows torch is CPU-only: uv's torch backend picks the build that
        matches the driver instead.
        """
        uv = cls._find_uv()
        cuda = '+cu' in (torch_version() or '')
        if uv and cuda:
            return [uv, 'pip', 'install', '--python', sys.executable,
                    '--upgrade-package', name, '--torch-backend=auto', requirement]
        cmd = cls._pip_install_cmd() + ['-U', requirement]
        if cuda:
            cls._refuse_cuda_torch_replacement(cmd)
        return cmd

    @staticmethod
    def _refuse_cuda_torch_replacement(cmd: list[str]) -> None:
        try:
            report = json.loads(subprocess.run(cmd + ['--dry-run', '--quiet', '--report', '-'],
                                               check=True, capture_output=True).stdout)
        except subprocess.CalledProcessError as e:
            raise ValueError(f"Could not install {cmd[-1]}:\n"
                             f"{e.stderr.decode(errors='replace').strip()[-2000:]}") from e
        names = {item['metadata']['name'].lower() for item in report.get('install', [])}
        if names & {'torch', 'torchvision'}:
            raise CudaTorchUpgradeError(torch_version())

    @staticmethod
    def _find_uv() -> str | None:
        # the launchers install uv in ~/.local/bin, not always on the backend's PATH
        local = Path.home() / '.local' / 'bin' / ('uv.exe' if os.name == 'nt' else 'uv')
        return shutil.which('uv') or (str(local) if local.is_file() else None)

    @classmethod
    def _pip_install_cmd(cls) -> list[str]:
        """Install command for the running interpreter.

        Envs created by uv have no pip module, so fall back to uv targeting this env.
        """
        if util.find_spec('pip') is not None:
            return [sys.executable, '-m', 'pip', 'install']
        uv = cls._find_uv()
        if uv:
            return [uv, 'pip', 'install', '--python', sys.executable]
        raise ValueError(f"Neither pip nor uv is available to install packages into {sys.executable}")

    @staticmethod
    def _zip_url(git_url: str) -> str:
        """The archive of the default branch (`HEAD`) of a repository, from its web, clone or
        ssh (`git@host:owner/repo.git`) address."""
        url = git_url.strip()
        ssh = re.fullmatch(r'(?:ssh://)?git@([^:/]+)[:/](.+)', url)
        if ssh:
            url = f'https://{ssh.group(1)}/{ssh.group(2)}'
        elif '://' not in url:
            url = f'https://{url}'
        parts = urlsplit(url)
        host = (parts.hostname or '').removeprefix('www.')
        path = parts.path.strip('/').removesuffix('.git')
        archive = GIT_ARCHIVES.get(host)
        if archive is None:
            raise ValueError(f"Unsupported git host in URL: {git_url!r}")
        if path.count('/') < 1:
            raise ValueError(f"Not a repository URL: {git_url!r}")
        return f'https://{host}/{path}{archive}'
