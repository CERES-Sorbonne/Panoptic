import logging
import random
import ssl
import threading
import time
from collections import defaultdict
from typing import Callable
from urllib.parse import urlsplit

import httpx

from panoptic.core.databases.datadb.models import FileSource, UpsertCommit
from panoptic.core.file_source.base import FileSourceReader, FolderNode, ItemRef, ScanError, update_file_source
from panoptic.core.file_source.iiif_config import IIIFSourceConfig
from panoptic.core.file_source.processing import IMAGE_EXTENSIONS, ImageTypeSpec, process_bytes
from panoptic.core.task.task import TaskCancelled

logger = logging.getLogger('IIIFFileSourceReader')

# Network-bound work → threads. Kept low to stay polite: strict hosts like
# Gallica/BnF return HTTP 429 (Too Many Requests) under heavier concurrency.
MAX_WORKERS = 3
HTTP_TIMEOUT = 30.0
MAX_RETRIES = 6          # on 429 / 503 / transient network errors
INIT_BACKOFF = 2.0       # first retry wait (seconds); doubles each attempt
MAX_BACKOFF = 30.0       # cap for a single backoff sleep (seconds)
# Throttle: strict hosts (Gallica/BnF) 429 on bursts of requests. The requests to one host are
# paced, across all readers, to one per `rate_limit_ms` of the source (`IIIFSourceConfig`).

# IIIF Presentation context markers used to sniff the major version.
_V3_CTX = 'presentation/3/context.json'
_V2_CTX = 'presentation/2/context.json'

# Some IIIF hosts (e.g. Gallica/BnF) reject requests without complete browser-like headers.
HTTP_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/124.0 Safari/537.36'
    ),
    'Accept': 'application/json, application/ld+json, */*',
    'Accept-Language': 'en-US,en;q=0.9',
    'Accept-Encoding': 'gzip, deflate',
    'DNT': '1',
    'Connection': 'keep-alive',
    'Upgrade-Insecure-Requests': '1',
}


class _RateLimiter:
    """Thread-safe minimum-interval gate shared by all download workers of a host.

    Holds the lock across the sleep so request *starts* are serialized to one per
    interval — a single request flow per host regardless of worker count.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self, interval: float):
        with self._lock:
            delay = self._next - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._next = time.monotonic() + interval


_limiters: defaultdict[str, _RateLimiter] = defaultdict(_RateLimiter)
_limiters_lock = threading.Lock()


def _limiter_of(url: str) -> _RateLimiter:
    with _limiters_lock:
        return _limiters[urlsplit(url).netloc]


class IIIFHttp:
    """The HTTP requests of one source, with its credentials, TLS, proxy and pace. Shared by the
    download threads. The credentials and headers go to the hosts `config.trusts` for `root`."""

    def __init__(self, config: IIIFSourceConfig, root: str = '',
                 is_cancelled: Callable[[], bool] = lambda: False):
        verify: bool | ssl.SSLContext = config.ssl_verify
        try:
            if verify and config.custom_ca_path:
                # the authorities of the system, and this one
                verify = ssl.create_default_context()
                verify.load_verify_locations(cafile=config.custom_ca_path)
            self._client = httpx.Client(
                timeout=HTTP_TIMEOUT, follow_redirects=True, verify=verify,
                proxy=config.proxy_url or None,
                headers=HTTP_HEADERS, event_hooks={'request': [self._set_credentials]})
        except Exception as e:   # no such certificate file, not a proxy URL
            raise ScanError(f'Wrong connection options: {type(e).__name__}: {e}') from e
        self._config = config
        self._root = root
        self._own_headers = config.apply_all_headers({})
        self._interval = max(0, config.rate_limit_ms or 0) / 1000
        self._is_cancelled = is_cancelled

    def close(self) -> None:
        self._client.close()

    def _set_credentials(self, request: httpx.Request) -> None:
        """Called for each request, redirects included (they copy the headers of the first one)."""
        trusted = self._config.trusts(str(request.url), self._root)
        for name, value in self._own_headers.items():
            if trusted:
                request.headers[name] = value
            elif name in request.headers:
                default = httpx.Headers(HTTP_HEADERS).get(name)
                if default is not None:
                    request.headers[name] = default
                else:
                    del request.headers[name]

    def _no_credentials_note(self, url: str) -> str:
        """Why `url` may have refused the request, when it did not get the credentials."""
        if not self._own_headers or self._config.trusts(url, self._root):
            return ''
        return (f' ({urlsplit(url).hostname} is not the host of the source: it does not get its '
                f'credentials, see auth_hosts)')

    def get(self, url: str, retries: int = MAX_RETRIES) -> httpx.Response:
        """GET with exponential backoff on 429/503 (honoring Retry-After) and transient errors.

        Shared by import-time downloads and the serve-time /image/raw proxy, so both paths
        get the same politeness/retry/auth treatment instead of diverging.
        """
        backoff = INIT_BACKOFF
        for attempt in range(1, retries + 1):
            _limiter_of(url).wait(self._interval)
            wait = backoff
            try:
                resp = self._client.get(url)
            except httpx.TransportError as e:   # connection, timeout
                if attempt == retries or isinstance(e, httpx.UnsupportedProtocol):
                    raise
                reason = f'{type(e).__name__}: {e}'
            else:
                if resp.status_code not in (429, 503) or attempt == retries:
                    resp.raise_for_status()
                    return resp
                reason = f'HTTP {resp.status_code}'
                try:
                    wait = float(resp.headers.get('Retry-After') or backoff)
                except ValueError:
                    pass
            # Jitter so concurrent workers desync instead of retrying in lockstep.
            wait = min(wait, MAX_BACKOFF) + random.uniform(0, 1)
            logger.warning('%s (attempt %d/%d), next try in %.1fs: %s', reason, attempt, retries,
                           wait, url)
            self._pause(wait)
            backoff *= 2
        raise RuntimeError(f'failed to fetch {url}')

    def _pause(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if self._is_cancelled():
                raise TaskCancelled()
            time.sleep(min(left, 0.2))

    def get_json(self, url: str, retries: int = MAX_RETRIES) -> dict:
        """The IIIF document at `url`. Raises `ScanError`, with a message for the user."""
        logger.debug('GET %s', url)
        try:
            doc = self.get(url, retries).json()
        except httpx.HTTPStatusError as e:
            raise ScanError(f'Cannot read {url}: HTTP {e.response.status_code} '
                            f'{e.response.reason_phrase}{self._no_credentials_note(url)}') from e
        except ValueError as e:
            raise ScanError(f'Cannot read {url}: the response is not JSON') from e
        except Exception as e:
            raise ScanError(f'Cannot read {url}: {type(e).__name__}: {e}') from e
        if not isinstance(doc, dict):
            raise ScanError(f'{url} is not a IIIF collection or manifest')
        return doc


def _process_iiif_item(fetch_url: str, http: IIIFHttp, image_types: list[ImageTypeSpec]) -> dict | None:
    """Runs in a worker thread: download the full-size image, sha1, thumbnails.

    None when there is no usable image: an unreadable answer (e.g. an error page) is not kept,
    the next resync asks again."""
    try:
        raw = http.get(fetch_url).content
    except Exception as e:
        refused = isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403)
        logger.error('Download failed for %s: %s: %s%s', fetch_url, type(e).__name__, e,
                     http._no_credentials_note(fetch_url) if refused else '')
        return None
    result = process_bytes(raw, image_types)
    if result['error']:
        logger.error('Not an image: %s: %s', fetch_url, result['error'])
        return None
    logger.debug('Downloaded %s: %d KB, %sx%s %s', fetch_url, len(raw) // 1024, result['width'],
                 result['height'], result['format'])
    return result


class IIIFFileSourceReader(FileSourceReader):
    dtype = 'iiif'
    executor = 'thread'
    worker_fn = staticmethod(_process_iiif_item)
    exact_names = False   # a document that cannot be read goes by the label of its reference

    def __init__(self, project, root: str, config: IIIFSourceConfig | None = None,
                 image_types: list[ImageTypeSpec] | None = None):
        super().__init__(project, root.strip())
        self.config = config or IIIFSourceConfig()
        self.max_workers = MAX_WORKERS
        self.image_types = image_types if image_types is not None else [
            (t.id, t.format, t.width, t.height)
            for t in project.get_image_types()
            if t.auto_gen
        ]
        self._http_client: IIIFHttp | None = None
        # Name of a new source, from its entry document
        self._name: str | None = None

    @property
    def http(self) -> IIIFHttp:
        if self._http_client is None:
            self._http_client = IIIFHttp(self.config, self.root, lambda: self.is_cancelled())
        return self._http_client

    def close(self) -> None:
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def worker_args(self, item: ItemRef) -> tuple:
        return (item.fetch, self.http, self.image_types)

    def fetch_bytes(self, ref: str) -> bytes:
        """Full-resolution fetch — used by the /image/raw proxy, with the same
        retry/auth/rate-limit treatment as import downloads."""
        try:
            return self.http.get(ref).content
        finally:
            self.close()

    # ------------------------------------------------------------------
    # Probing (used by the /iiif/test route — same parsing as a real import,
    # so the "test connection" preview can't drift from what import actually sees)
    # ------------------------------------------------------------------

    def probe(self) -> dict:
        try:
            entry = self.http.get_json(self.root, retries=2)
            node_type = self._check_entry(entry)
        except ScanError as e:
            return {'success': False, 'error': str(e)}
        finally:
            self.close()
        version = self._detect_version(entry)
        item_count = (
            len(self._collection_children(entry, version))
            if node_type == 'Collection'
            else len(self._manifest_canvases(entry, version))
        )
        return {
            'success': True,
            'title': self._node_id(entry),
            'label': self._label(entry, version),
            'version': version,
            'type': node_type,
            'itemCount': item_count,
        }

    # ------------------------------------------------------------------
    # Source bootstrap
    # ------------------------------------------------------------------

    def _existing_source(self) -> FileSource | None:
        return next((s for s in self.project.get_file_sources()
                     if s.dtype == 'iiif' and s.root_url == self.root), None)

    def existing_source_id(self) -> int | None:
        existing = self._existing_source()
        return existing.id if existing else None

    def _use_stored_config(self) -> None:
        """Complete the config of this import with the one the source has: what the import gives
        (e.g. a new token) wins."""
        existing = self._existing_source()
        if existing:
            self.config = IIIFSourceConfig.from_dict(existing.metadata).updated_with(self.config)

    def ensure_source(self) -> int:
        """The entry document was read: the config works, a known source keeps it."""
        if self.file_source_id is not None:
            return self.file_source_id

        existing = self._existing_source()
        if existing:
            self.file_source_id = existing.id
            if existing.metadata != self.config.to_dict():
                self.save_config()
            return self.file_source_id

        fs_id = self.project.allocate_file_sources(1)
        if isinstance(fs_id, range):
            fs_id = fs_id.start
        name = self._name or self.root
        commit = UpsertCommit()
        commit.file_sources[fs_id] = FileSource(
            id=fs_id, dtype='iiif', name=name, root_url=self.root,
            metadata=self.config.to_dict(),
        )
        self.project.apply_upsert_commit('iiif_import', commit)
        logger.info('created file source %s (%r)', fs_id, name)
        self.file_source_id = fs_id
        return fs_id

    def save_config(self) -> None:
        """Persist the current config (e.g. updated import history) to the FileSource row."""
        if self.file_source_id is None:
            return
        update_file_source(self.project, self.file_source_id, 'iiif_import', metadata=self.config.to_dict())

    def on_scan_failed(self, fs_id: int, error: str, removed: int = 0) -> None:
        super().on_scan_failed(fs_id, error, removed)
        # in the stored config: the one of this import may be what failed
        existing = self._existing_source()
        if existing is None:
            return
        config = IIIFSourceConfig.from_dict(existing.metadata)
        config.update_import_history(status='failed', count=0, total=config.import_history.total_canvases)
        update_file_source(self.project, fs_id, 'iiif_import', metadata=config.to_dict())

    def on_import_complete(self, fs_id: int, done: int, failed: int, total: int, removed: int = 0,
                           skipped: int = 0, unread: int = 0) -> None:
        super().on_import_complete(fs_id, done, failed, total, removed, skipped, unread)
        status = 'partial' if failed or unread or done < total else 'success'
        self.config.update_import_history(status=status, count=done - failed, total=total)
        self.save_config()

    # ------------------------------------------------------------------
    # Traversal — builds folder tree (preorder, parents first) + canvas items
    # ------------------------------------------------------------------

    def scan(self) -> tuple[list[FolderNode], list[ItemRef]]:
        self._use_stored_config()
        entry = self.http.get_json(self.root)
        node_type = self._check_entry(entry)
        version = self._detect_version(entry)
        self._name = self._label(entry, version)
        logger.info('scanning %s: %s %r, IIIF v%s', self.root, node_type, self._name, version)

        folder_nodes: list[FolderNode] = []
        items: list[ItemRef] = []
        self._collect(entry, version, parent_path=None, folder_nodes=folder_nodes, items=items)
        logger.info('scan done: %d folder(s), %d image(s)', len(folder_nodes), len(items))
        return folder_nodes, items

    def _check_entry(self, node: dict) -> str:
        """The type of a document that holds images: 'Collection' or 'Manifest'."""
        node_type = self._node_type(node)
        if node_type not in ('Collection', 'Manifest') or not self._node_id(node):
            raise ScanError(f'{self.root} is not a IIIF collection or manifest')
        return node_type

    def _collect(self, node: dict, version: int, parent_path: str | None,
                 folder_nodes: list[FolderNode], items: list[ItemRef]):
        if self.is_cancelled():
            return

        node_id = self._node_id(node)
        label = self._label(node, version) or node_id
        folder_nodes.append(FolderNode(path=node_id, name=label, parent_path=parent_path))

        if self._node_type(node) == 'Collection':
            for child in self._collection_children(node, version):
                if self.is_cancelled():
                    return
                self._collect_child(child, version, node_id, folder_nodes, items)
        else:
            canvases = self._manifest_canvases(node, version)
            before = len(items)
            for canvas in canvases:
                self._collect_canvas(canvas, version, node_id, items)
            logger.debug('manifest %r: %d canvas(es), %d with a usable image', label, len(canvases),
                         len(items) - before)

    def _collect_child(self, child: dict, version: int, parent_path: str,
                       folder_nodes: list[FolderNode], items: list[ItemRef]):
        child_id = self._node_id(child)
        if not child_id:
            return
        # Children are usually references — fetch the full document.
        full, full_version = None, version
        try:
            full = self.http.get_json(child_id)
            full_version = self._detect_version(full)
        except ScanError as e:
            logger.error('%s', e)
        if full is None or self._node_type(full) not in ('Collection', 'Manifest') or not self._node_id(full):
            full, full_version = child, version   # maybe embedded whole in its parent
            if not (self._collection_children(child, version) or self._manifest_canvases(child, version)):
                folder_nodes.append(FolderNode(path=child_id, name=self._label(child, version) or child_id,
                                               parent_path=parent_path, unread=True))
                return
        self._collect(full, full_version, parent_path, folder_nodes, items)

    def _collect_canvas(self, canvas: dict, version: int, manifest_path: str, items: list[ItemRef]):
        body = self._canvas_image_body(canvas, version)
        if not body:
            logger.warning('canvas %s left out: no image body', self._node_id(canvas))
            return
        url = self._image_url(body, version)
        if not url:
            logger.warning('canvas %s left out: no image url', self._node_id(canvas))
            return
        # name (stored in file.name) is the full-res URL, returned verbatim by the serve
        # resolver for /image/raw. The same full-res URL is used at import time for
        # sha1 + thumbnail generation.
        items.append(ItemRef(folder_path=manifest_path, name=url, fetch=url))

    # ------------------------------------------------------------------
    # HTTP / parsing helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _detect_version(node: dict) -> int:
        ctx = node.get('@context', '')
        flat = ' '.join(ctx) if isinstance(ctx, list) else str(ctx)
        if _V2_CTX in flat:
            return 2
        return 3  # default to current

    @staticmethod
    def _node_id(node: dict) -> str | None:
        return node.get('id') or node.get('@id')

    @staticmethod
    def _node_type(node: dict) -> str:
        # v3: 'Collection'/'Manifest'/'Canvas'; v2: 'sc:Collection'/'sc:Manifest'/'sc:Canvas'
        t = node.get('type') or node.get('@type') or ''
        if isinstance(t, list):
            t = next((x for x in t if 'Collection' in x or 'Manifest' in x or 'Canvas' in x), t[0] if t else '')
        return t.split(':')[-1]

    @staticmethod
    def _label(node: dict, version: int) -> str | None:
        label = node.get('label')
        if label is None:
            return None
        if version >= 3 and isinstance(label, dict):
            # language map: {"en": ["..."], "none": ["..."]}
            for key in ('en', 'none'):
                if key in label and label[key]:
                    return str(label[key][0])
            for vals in label.values():
                if vals:
                    return str(vals[0])
            return None
        if isinstance(label, list):
            first = label[0]
            return first.get('@value') if isinstance(first, dict) else str(first)
        return str(label)

    @staticmethod
    def _collection_children(node: dict, version: int) -> list[dict]:
        if version >= 3:
            return [c for c in node.get('items', [])
                    if IIIFFileSourceReader._node_type(c) in ('Collection', 'Manifest')]
        return list(node.get('collections', [])) + list(node.get('manifests', []))

    @staticmethod
    def _manifest_canvases(node: dict, version: int) -> list[dict]:
        if version >= 3:
            return list(node.get('items', []))
        sequences = node.get('sequences') or []
        canvases = []
        for seq in sequences:
            canvases.extend(seq.get('canvases', []))
        return canvases

    @staticmethod
    def _canvas_image_body(canvas: dict, version: int) -> dict | None:
        if version >= 3:
            for page in canvas.get('items', []):
                for anno in page.get('items', []):
                    body = anno.get('body')
                    if isinstance(body, list):
                        body = body[0] if body else None
                    if body:
                        return body
            return None
        for image in canvas.get('images', []):
            res = image.get('resource')
            if res:
                return res
        return None

    @staticmethod
    def _image_service_id(body: dict) -> str | None:
        service = body.get('service')
        if not service:
            return None
        if isinstance(service, list):
            service = service[0] if service else None
        if not isinstance(service, dict):
            return None
        return service.get('id') or service.get('@id')

    @classmethod
    def _image_url(cls, body: dict, version: int) -> str | None:
        """Best full-resolution image URL for a canvas image body.

        Prefer the body id when it is already a complete image request (the IIIF
        cookbook/most servers point it at the default rendition). Otherwise build a
        full-size request from the Image Service, using the version-correct size
        keyword (v3 = ``max``, v2 = ``full``). Falls back to the raw body id.
        """
        body_id = cls._node_id(body)
        if body_id and ('/full/' in body_id or body_id.lower().endswith(IMAGE_EXTENSIONS)):
            return body_id
        service_id = cls._image_service_id(body)
        if service_id:
            size = 'max' if version >= 3 else 'full'
            return f"{service_id.rstrip('/')}/full/{size}/0/default.jpg"
        return body_id
