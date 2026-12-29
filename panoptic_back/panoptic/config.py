"""Panoptic configuration: TOML file (--config, PANOPTIC_CONFIG or DEFAULT_CONFIG), then env vars, then CLI options."""
from __future__ import annotations

import os
import msgspec
import msgspec.toml

DEFAULT_DB = os.path.join('~', '.panoptic', 'panoptic.db')
DEFAULT_CONFIG = os.path.join('~', '.panoptic', 'panoptic_config.toml')
DEFAULT_PORT = 8000
#: only this machine: the server has no login
DEFAULT_HOST = '127.0.0.1'


class ConfigError(Exception):
    pass


class DataPath(msgspec.Struct, forbid_unknown_fields=True):
    path: str
    alias: str | None = None


class PanopticConfig(msgspec.Struct, forbid_unknown_fields=True, kw_only=True):
    db: str = DEFAULT_DB
    port: int = DEFAULT_PORT
    host: str = DEFAULT_HOST
    allowed_origins: list[str] = []
    gzip: bool | None = None
    watch_plugins: bool = False
    data_paths: list[DataPath] = []
    #: a client gone this long (closed tab, computer asleep) leaves its project, which closes when
    #: nobody else is on it and its jobs are over
    idle_close_seconds: float = 300


def resolve_db(path: str, base: str | None = None) -> str:
    """A folder means <folder>/panoptic.db."""
    path = os.path.expanduser(path)
    path = os.path.abspath(os.path.join(base, path) if base else path)
    if os.path.isdir(path):
        path = os.path.join(path, 'panoptic.db')
    return path


def _check_origins(origins: list[str]) -> list[str]:
    """Origins as browsers send them: scheme://host[:port], lower case, without a final slash."""
    checked = []
    for origin in origins:
        origin = origin.strip().rstrip('/').lower()
        scheme, _, netloc = origin.partition('://')
        if not scheme or not netloc or '/' in netloc or '*' in netloc:
            raise ConfigError(f"allowed_origins: {origin!r} must look like https://example.org:8000")
        checked.append(origin)
    return checked


def _read_file(path: str) -> PanopticConfig:
    try:
        with open(path, 'rb') as f:
            config = msgspec.toml.decode(f.read(), type=PanopticConfig)
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e}") from e
    except (msgspec.ValidationError, msgspec.DecodeError) as e:
        raise ConfigError(f"invalid config file {path}: {e}") from e
    base = os.path.dirname(path)
    config.db = resolve_db(config.db, base)
    for data_path in config.data_paths:
        data_path.path = os.path.realpath(os.path.join(base, os.path.expanduser(data_path.path)))
        data_path.alias = data_path.alias or os.path.basename(data_path.path) or data_path.path
    return config


def _apply_env(config: PanopticConfig, env) -> None:
    if env.get('PANOPTIC_DB'):
        config.db = resolve_db(env['PANOPTIC_DB'])
    elif env.get('PANOPTIC_DATA_DIR'):
        config.db = os.path.join(os.path.abspath(os.path.expanduser(env['PANOPTIC_DATA_DIR'])), 'panoptic.db')
    if env.get('PANOPTIC_PORT'):
        try:
            config.port = int(env['PANOPTIC_PORT'])
        except ValueError:
            raise ConfigError(f"PANOPTIC_PORT must be an integer, got {env['PANOPTIC_PORT']!r}")
    if env.get('PANOPTIC_HOST'):
        config.host = env['PANOPTIC_HOST']
    if env.get('PANOPTIC_ALLOWED_ORIGINS'):
        config.allowed_origins = [o for o in env['PANOPTIC_ALLOWED_ORIGINS'].split(',') if o.strip()]
    if env.get('PANOPTIC_WATCH_PLUGINS'):
        config.watch_plugins = env['PANOPTIC_WATCH_PLUGINS'] == '1'
    if env.get('PANOPTIC_IDLE_CLOSE'):
        try:
            config.idle_close_seconds = float(env['PANOPTIC_IDLE_CLOSE'])
        except ValueError:
            raise ConfigError(f"PANOPTIC_IDLE_CLOSE must be a number of seconds, got {env['PANOPTIC_IDLE_CLOSE']!r}")
    if config.gzip is None:
        config.gzip = bool(env.get('PANOPTIC_REMOTE'))


def load_config(path: str | None = None, db: str | None = None, env=None, host: str | None = None) -> PanopticConfig:
    env = os.environ if env is None else env
    path = path or env.get('PANOPTIC_CONFIG')
    if not path and os.path.isfile(os.path.expanduser(DEFAULT_CONFIG)):
        path = DEFAULT_CONFIG
    config = _read_file(os.path.abspath(os.path.expanduser(path))) if path else PanopticConfig()
    if not path:
        config.db = resolve_db(config.db)
    _apply_env(config, env)
    if db:
        config.db = resolve_db(db)
    if host:
        config.host = host
    config.allowed_origins = _check_origins(config.allowed_origins)
    return config


def is_allowed_path(path: str, config: PanopticConfig | None = None) -> bool:
    """Without data_paths everything is allowed; symlinks and '..' are resolved first."""
    config = config or get_config()
    if not config.data_paths:
        return True
    real = os.path.normcase(os.path.realpath(path))
    for data_path in config.data_paths:
        root = os.path.normcase(data_path.path)
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            return True
    return False


class BadPath(ValueError):
    """What a client gave is not a path."""


class ForbiddenPath(Exception):
    """A path a client may not use."""


def require_allowed_path(path: str) -> None:
    """Refuse a path a client gave: BadPath when it is not one, ForbiddenPath when it is outside
    `data_paths`."""
    if '\0' in path:
        raise BadPath('Not a path')
    if not is_allowed_path(path):
        raise ForbiddenPath(f'{path} is outside the allowed data paths')


_config: PanopticConfig | None = None


def get_config() -> PanopticConfig:
    global _config
    if _config is None:
        _config = load_config()
    return _config


def set_config(config: PanopticConfig | None) -> None:
    global _config
    _config = config
