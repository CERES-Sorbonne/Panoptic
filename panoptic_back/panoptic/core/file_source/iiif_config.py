"""How to reach a IIIF source: its credentials and its connection options.

They are kept in project.db as the access of the source (`SourceAccess`), with the host they were given for."""
from dataclasses import asdict, dataclass, field, replace
from typing import Literal, Optional
from urllib.parse import urlsplit, urlunsplit

from panoptic.panoptic_databases.project.reader import SourceAccess

#: what a client sees in place of the login of a proxy
MASK = '***'

#: the options an import request can carry
_SETTINGS = ('auth', 'headers', 'auth_hosts', 'rate_limit_ms', 'ssl_verify', 'custom_ca_path', 'proxy_url')


@dataclass
class IIIFAuth:
    """Authentication configuration for IIIF sources."""
    type: Literal['none', 'bearer', 'basic', 'custom'] = 'none'
    token: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> 'IIIFAuth':
        if not data:
            return cls()
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class IIIFSourceConfig:
    auth: IIIFAuth = field(default_factory=IIIFAuth)
    headers: Optional[dict[str, str]] = None
    #: hosts that get the credentials and headers with the one of the source (and their
    #: subdomains): the documents of a source may name any host of the web
    auth_hosts: Optional[list[str]] = None
    rate_limit_ms: int = 500
    ssl_verify: bool = True
    custom_ca_path: Optional[str] = None
    proxy_url: Optional[str] = None

    def updated_with(self, new: 'IIIFSourceConfig') -> 'IIIFSourceConfig':
        """This (stored) config with the settings `new` gives. A setting is given when
        `from_dict` read it, even with its default value (`auth: {'type': 'none'}` removes the
        credentials), or when it differs from the default."""
        default = IIIFSourceConfig()
        given = getattr(new, '_given', frozenset())
        return replace(self, **{k: getattr(new, k) for k in _SETTINGS
                                if k in given or getattr(new, k) != getattr(default, k)})

    def to_access(self, root: str) -> SourceAccess:
        """What project.db keeps. The proxy goes with the secrets: its URL can hold a login."""
        auth = {k: v for k, v in self.auth.to_dict().items() if v is not None}
        if self.proxy_url:
            auth['proxy_url'] = self.proxy_url
        return SourceAccess(
            host=host_of(root), auth=None if auth == {'type': 'none'} else auth, headers=self.headers or None,
            settings={'auth_hosts': self.auth_hosts, 'rate_limit_ms': self.rate_limit_ms,
                      'ssl_verify': self.ssl_verify, 'custom_ca_path': self.custom_ca_path})

    @classmethod
    def from_access(cls, access: SourceAccess | None, root: str) -> 'IIIFSourceConfig':
        """The options of a source. Its secrets are left out when its address moved to another host: they
        must be given again for this one."""
        if access is None:
            return cls()
        data = dict(access.settings or {})
        if access.host == host_of(root):
            auth = dict(access.auth or {})
            data |= {'proxy_url': auth.pop('proxy_url', None), 'auth': auth, 'headers': access.headers}
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> 'IIIFSourceConfig':
        """The options of an import request; an unknown one is left out."""
        if not data:
            return cls()

        parsed = {}
        for k, v in data.items():
            if k not in cls.__dataclass_fields__:
                continue
            if k == 'auth':
                parsed[k] = IIIFAuth.from_dict(v)
            else:
                parsed[k] = v

        config = cls(**parsed)
        config._given = frozenset(k for k in _SETTINGS if data.get(k))
        return config

    def apply_auth_headers(self, headers: dict) -> dict:
        """Apply authentication to request headers based on config.

        Returns modified headers dict.
        """
        if not self.auth or self.auth.type == 'none':
            return headers

        if self.auth.type == 'bearer' and self.auth.token:
            headers['Authorization'] = f"Bearer {self.auth.token}"
        elif self.auth.type == 'basic' and self.auth.username and self.auth.password:
            import base64
            credentials = base64.b64encode(
                f"{self.auth.username}:{self.auth.password}".encode()
            ).decode()
            headers['Authorization'] = f"Basic {credentials}"
        elif self.auth.type == 'custom' and self.auth.token:
            headers['X-API-Key'] = self.auth.token

        return headers

    def apply_custom_headers(self, headers: dict) -> dict:
        """Apply custom headers from config.

        Returns modified headers dict.
        """
        if self.headers:
            headers.update(self.headers)
        return headers

    def apply_all_headers(self, headers: dict) -> dict:
        """Apply both auth and custom headers.

        Returns modified headers dict.
        """
        headers = self.apply_auth_headers(headers)
        headers = self.apply_custom_headers(headers)
        return headers

    def trusts(self, url: str, root: str) -> bool:
        """Whether a request to `url` carries the credentials and headers of the source of `root`:
        its host, a subdomain of it, or one of `auth_hosts`. Never in clear for an https source."""
        to, source = urlsplit(url), urlsplit(root)
        if source.scheme == 'https' and to.scheme != 'https':
            return False
        host = to.hostname or ''
        own = [source.hostname] if _port(to) == _port(source) else []
        return any(host == h or host.endswith(f'.{h}')
                   for h in (n.lower().strip('.') for n in [*own, *(self.auth_hosts or [])] if n) if h)


def masked_access(access: SourceAccess | None) -> dict | None:
    """What a client sees of an access: that there are secrets, never one of them."""
    if access is None:
        return None
    auth = access.auth or {}
    return {'host': access.host, 'auth': auth.get('type', 'none'), 'username': auth.get('username'),
            'headers': sorted(access.headers or {}),
            'proxy_url': _without_login(auth['proxy_url']) if auth.get('proxy_url') else None,
            'settings': access.settings}


def host_of(url: str) -> str:
    """The server of an address, with its scheme and its port."""
    parts = urlsplit(url)
    return f'{parts.scheme}://{parts.netloc.rsplit("@", 1)[-1]}'.lower()


def _port(parts) -> int | None:
    """The port of a split URL, None for the default one of its scheme."""
    return None if parts.port == {'http': 80, 'https': 443}.get(parts.scheme) else parts.port


def _without_login(url: str) -> str:
    parts = urlsplit(url)
    if '@' not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=f"{MASK}@{parts.netloc.rsplit('@', 1)[1]}"))
