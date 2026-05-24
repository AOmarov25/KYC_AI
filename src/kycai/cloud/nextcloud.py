"""Async Nextcloud OCS + WebDAV client + per-user provisioning.

Two responsibilities living in one module because the surface is
small and they share the auth + URL plumbing:

1. **Provisioning** — create / read / delete a Nextcloud user account
   from our admin credentials, set the 2 GB quota, generate the random
   per-user password we then store encrypted in
   ``users.nextcloud_password_enc``. Wrapped by
   :func:`ensure_provisioned`, which the Telegram handlers call on the
   first ``/cloud …`` use of each enterprise/admin user.

2. **File ops on behalf of a user** — list, read, write, delete,
   mkdir, search, share. Authenticated with the user's own password
   so Nextcloud's per-user encryption layer transparently decrypts on
   read and re-encrypts on write. The bot never holds the user's
   plaintext password in memory across requests; it decrypts from the
   DB row, uses it for one HTTP call, and discards.

The OCS Provisioning API is documented at:
    https://docs.nextcloud.com/server/latest/admin_manual/configuration_user/instruction_set_for_users.html

WebDAV is the standard ``/remote.php/dav/files/<userid>/<path>``.

All HTTP calls go through one shared ``httpx.AsyncClient`` per
:class:`NextcloudClient` instance — short timeouts, no retries (the
caller decides whether a transient failure is worth retrying).
"""

from __future__ import annotations

import secrets
import string
import tempfile
from dataclasses import dataclass
from typing import IO, Any
from xml.etree import ElementTree as ET

import httpx
import structlog

log = structlog.get_logger(__name__)


# Reasonable client-side caps — defence in depth on top of Nextcloud's
# per-user 2 GB quota. The 50 MB read cap matches our Telegram cloud
# Bot API ceiling; reading anything larger from cloud is pointless
# because we couldn't ship it back to the user anyway.
DEFAULT_TIMEOUT_S: float = 30.0
MAX_READ_BYTES: int = 50 * 1024 * 1024
MAX_WRITE_BYTES: int = 50 * 1024 * 1024

# Streaming I/O for archive operations (cloud_archive / cloud_extract).
# These bypass the 50 MB single-file cap above to let the bot pack /
# unpack zip blobs up to the user's 2 GB quota. SpooledTemporaryFile
# keeps small payloads in RAM and spills to disk past the threshold,
# so a 2 GB read won't blow the bot's working set.
MAX_ARCHIVE_BYTES: int = 2 * 1024 * 1024 * 1024  # 2 GiB
ARCHIVE_TIMEOUT_S: float = 300.0
ARCHIVE_SPOOL_THRESHOLD: int = 128 * 1024 * 1024  # in-RAM cap before spool→disk
_ARCHIVE_CHUNK_SIZE: int = 64 * 1024
DAV_NS: str = "DAV:"
OC_NS: str = "http://owncloud.org/ns"


class CloudError(Exception):
    """Generic failure in the cloud client. Carries a short reason."""


class CloudUnavailable(CloudError):
    """Configuration is incomplete or Nextcloud is unreachable."""


class CloudNotFound(CloudError):
    """The requested path does not exist in the user's Nextcloud."""


class CloudQuotaExceeded(CloudError):
    """Write would push the user over their 2 GB quota."""


# --- helpers ----------------------------------------------------------------


def _userid_for(tid: int) -> str:
    """Pick a deterministic Nextcloud userid from the Telegram id.

    ``tg<int>`` keeps the namespace flat and avoids special chars
    Nextcloud rejects (Russian usernames work too but make admin UI
    debugging awkward; the Telegram numeric id is unambiguous and
    stable for the lifetime of the account)."""
    return f"tg{tid}"


def _generate_password() -> str:
    """Generate a high-entropy password compatible with Nextcloud's
    default password policy (≥10 chars, mixed case, digit, symbol).

    Uses ``secrets`` so the value is suitable for credentials we'll
    persist encrypted at rest."""
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*-_=+"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(28))
        if (
            any(c.islower() for c in pw)
            and any(c.isupper() for c in pw)
            and any(c.isdigit() for c in pw)
            and any(c in "!@#$%^&*-_=+" for c in pw)
        ):
            return pw


def _normalize_path(path: str | None) -> str:
    """Normalise *path* for WebDAV.

    * Strip leading slashes so we can join cleanly.
    * Reject ``..`` traversals — there's no legitimate reason for the
      LLM (or any caller) to step out of its own root.
    * Collapse double slashes.
    """
    p = (path or "").strip()
    p = p.replace("\\", "/")
    while "//" in p:
        p = p.replace("//", "/")
    p = p.lstrip("/")
    parts = [seg for seg in p.split("/") if seg]
    if any(seg == ".." for seg in parts):
        raise CloudError("path traversal not allowed")
    return "/".join(parts)


# --- data classes ----------------------------------------------------------


@dataclass(frozen=True)
class CloudFile:
    """One entry returned by :meth:`NextcloudClient.list_dir`."""

    path: str          # path relative to the user's root, no leading slash
    is_dir: bool
    size: int          # bytes; 0 for directories
    last_modified: str | None = None   # RFC 1123 string, or None
    mime: str | None = None


@dataclass(frozen=True)
class CloudUsage:
    """Server-reported quota usage for one user."""

    used_bytes: int
    quota_bytes: int
    free_bytes: int


# --- the client ------------------------------------------------------------


class NextcloudClient:
    """Per-call lifetime client. Construct from an admin context (for
    provisioning) or a user context (for file ops). The two-context
    split keeps admin creds out of file-op code paths."""

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        if not base_url:
            raise CloudUnavailable("nextcloud_url is empty")
        if not username or not password:
            raise CloudUnavailable("nextcloud credentials missing")
        self._base = base_url.rstrip("/")
        self._auth = httpx.BasicAuth(username, password)
        self._timeout = httpx.Timeout(timeout_s, connect=5.0)
        self._userid = username

    # ------------------ HTTP helper -----------------------------------

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            auth=self._auth,
            timeout=self._timeout,
            follow_redirects=True,
            headers={"OCS-APIRequest": "true", "Accept": "application/json"},
        )

    def _ocs(self, *path: str) -> str:
        return f"{self._base}/ocs/v2.php/cloud/" + "/".join(p.strip("/") for p in path)

    def _dav(self, path: str) -> str:
        rel = _normalize_path(path)
        return f"{self._base}/remote.php/dav/files/{self._userid}/{rel}"

    # ------------------ provisioning ----------------------------------

    async def create_user(
        self,
        *,
        userid: str,
        password: str,
        quota_bytes: int,
        display_name: str | None = None,
    ) -> None:
        """Create a Nextcloud user via OCS Provisioning. Idempotent —
        a 102 (user exists) is treated as success."""
        async with self._client() as c:
            resp = await c.post(
                self._ocs("users"),
                data={
                    "userid": userid,
                    "password": password,
                    "quota": str(quota_bytes),
                    **({"displayName": display_name} if display_name else {}),
                },
            )
        code = _ocs_status_code(resp)
        if code in (100, 200):
            return
        if code == 102:
            log.info("nextcloud.user_already_exists", userid=userid)
            return
        raise CloudError(
            f"provisioning create_user failed: status={code} body={resp.text[:200]}"
        )

    async def set_user_password(
        self, *, userid: str, password: str
    ) -> None:
        """Reset a user's password via OCS Provisioning (admin-only)."""
        async with self._client() as c:
            resp = await c.put(
                self._ocs("users", userid),
                data={"key": "password", "value": password},
            )
        code = _ocs_status_code(resp)
        if code not in (100, 200):
            raise CloudError(
                f"set_user_password failed: status={code} body={resp.text[:200]}"
            )

    async def set_user_quota(
        self, *, userid: str, quota_bytes: int
    ) -> None:
        async with self._client() as c:
            resp = await c.put(
                self._ocs("users", userid),
                data={"key": "quota", "value": str(quota_bytes)},
            )
        code = _ocs_status_code(resp)
        if code not in (100, 200):
            raise CloudError(
                f"set_user_quota failed: status={code} body={resp.text[:200]}"
            )

    async def delete_user(self, *, userid: str) -> None:
        async with self._client() as c:
            resp = await c.delete(self._ocs("users", userid))
        code = _ocs_status_code(resp)
        if code not in (100, 200, 998):  # 998 = user not found, fine
            raise CloudError(
                f"delete_user failed: status={code} body={resp.text[:200]}"
            )

    async def get_usage(self) -> CloudUsage:
        """Return the connected user's quota usage. The OCS endpoint
        is ``/cloud/users/<self>`` and returns ``quota.used`` / ``quota.total``."""
        async with self._client() as c:
            resp = await c.get(self._ocs("users", self._userid))
        if resp.status_code != 200:
            raise CloudError(f"get_usage failed: {resp.status_code}")
        data = resp.json().get("ocs", {}).get("data", {})
        quota = data.get("quota", {}) or {}
        used = int(quota.get("used") or 0)
        # ``total`` is the human cap including any pre-quota allocation.
        total = int(quota.get("total") or 0)
        free = max(0, int(quota.get("free") or (total - used)))
        return CloudUsage(used_bytes=used, quota_bytes=total, free_bytes=free)

    # ------------------ WebDAV file ops -------------------------------

    async def mkdir(self, path: str) -> None:
        """Create a directory. Parents are *not* created automatically;
        callers should chain mkdir from the top down. Idempotent —
        409 (already exists) is treated as success."""
        url = self._dav(path)
        async with self._client() as c:
            resp = await c.request("MKCOL", url)
        if resp.status_code in (201, 405, 409):
            return
        raise CloudError(
            f"mkdir failed for {path!r}: status={resp.status_code}"
        )

    async def write(
        self, path: str, data: bytes, *, overwrite: bool = True
    ) -> int:
        """Upload *data* to *path*. Returns the bytes written."""
        if len(data) > MAX_WRITE_BYTES:
            raise CloudError(
                f"write would exceed client cap {MAX_WRITE_BYTES} bytes"
            )
        url = self._dav(path)
        headers: dict[str, str] = {}
        if not overwrite:
            headers["If-None-Match"] = "*"
        async with self._client() as c:
            resp = await c.put(url, content=data, headers=headers)
        if resp.status_code in (200, 201, 204):
            return len(data)
        if resp.status_code == 412:
            raise CloudError(f"file exists and overwrite=False: {path}")
        if resp.status_code == 507:   # Insufficient Storage
            raise CloudQuotaExceeded(f"quota exceeded writing {path}")
        if resp.status_code == 409:
            raise CloudError(
                f"parent directory missing for {path!r}: mkdir first"
            )
        raise CloudError(
            f"write failed for {path!r}: status={resp.status_code}"
        )

    async def read(self, path: str) -> bytes:
        """Download *path* as bytes. Refuses anything bigger than
        :data:`MAX_READ_BYTES` to keep the bot's memory bounded."""
        url = self._dav(path)
        async with self._client() as c:
            # HEAD first so a huge file doesn't even get streamed.
            head = await c.head(url)
            if head.status_code == 404:
                raise CloudNotFound(path)
            if head.status_code != 200:
                # Some servers respond 405 to HEAD on user data; fall
                # through to GET in that case.
                pass
            length = int(head.headers.get("Content-Length", "0") or 0)
            if length and length > MAX_READ_BYTES:
                raise CloudError(
                    f"file too large: {length} > {MAX_READ_BYTES} bytes"
                )
            resp = await c.get(url)
        if resp.status_code == 404:
            raise CloudNotFound(path)
        if resp.status_code != 200:
            raise CloudError(
                f"read failed for {path!r}: status={resp.status_code}"
            )
        if len(resp.content) > MAX_READ_BYTES:
            raise CloudError(
                f"file too large: {len(resp.content)} > {MAX_READ_BYTES} bytes"
            )
        return resp.content

    # ------------------ streaming I/O (archive ops) -------------------
    #
    # ``read``/``write`` above are capped at 50 MB to keep the regular
    # cloud_* tool surface bounded. The two methods below are used by
    # ``cloud_archive`` / ``cloud_extract`` to move zip blobs up to the
    # user's full 2 GB quota — they spool to disk past 128 MB so the
    # bot process never holds a multi-GB buffer in memory.

    def _archive_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            auth=self._auth,
            timeout=httpx.Timeout(ARCHIVE_TIMEOUT_S, connect=5.0),
            follow_redirects=True,
            headers={"OCS-APIRequest": "true", "Accept": "application/json"},
        )

    async def stream_read(
        self,
        path: str,
        *,
        max_bytes: int = MAX_ARCHIVE_BYTES,
    ) -> tempfile.SpooledTemporaryFile:
        """Stream *path* into a SpooledTemporaryFile, cursor at 0.

        Raises ``CloudNotFound`` for 404, ``CloudError`` for any
        other failure including over-size. Caller owns the returned
        spool and must ``close()`` it.
        """
        url = self._dav(path)
        spool: tempfile.SpooledTemporaryFile = tempfile.SpooledTemporaryFile(
            max_size=ARCHIVE_SPOOL_THRESHOLD, mode="w+b",
        )
        try:
            async with self._archive_client() as c:
                async with c.stream("GET", url) as resp:
                    if resp.status_code == 404:
                        raise CloudNotFound(path)
                    if resp.status_code != 200:
                        raise CloudError(
                            f"stream_read failed for {path!r}: "
                            f"status={resp.status_code}"
                        )
                    declared = int(resp.headers.get("Content-Length", "0") or 0)
                    if declared and declared > max_bytes:
                        raise CloudError(
                            f"file too large: {declared} > {max_bytes} bytes"
                        )
                    total = 0
                    async for chunk in resp.aiter_bytes(_ARCHIVE_CHUNK_SIZE):
                        total += len(chunk)
                        if total > max_bytes:
                            raise CloudError(
                                f"file too large: > {max_bytes} bytes"
                            )
                        spool.write(chunk)
            spool.seek(0)
            return spool
        except BaseException:
            spool.close()
            raise

    async def stream_write(
        self,
        path: str,
        source: IO[bytes] | bytes | bytearray,
        *,
        max_bytes: int = MAX_ARCHIVE_BYTES,
        overwrite: bool = True,
    ) -> int:
        """Upload a (potentially large) payload via streamed PUT.

        *source* may be raw bytes or a seekable binary file-like; in
        the latter case the caller keeps ownership and the cursor is
        rewound to 0 before the upload. Total payload size is
        enforced via *max_bytes*.
        """
        if isinstance(source, (bytes, bytearray)):
            size = len(source)
            if size > max_bytes:
                raise CloudError(
                    f"write would exceed cap {max_bytes} bytes ({size})"
                )
            body: Any = bytes(source)
        else:
            source.seek(0, 2)  # SEEK_END
            size = source.tell()
            source.seek(0)
            if size > max_bytes:
                raise CloudError(
                    f"write would exceed cap {max_bytes} bytes ({size})"
                )

            def _gen() -> Any:
                while True:
                    chunk = source.read(_ARCHIVE_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk

            body = _gen()

        url = self._dav(path)
        headers: dict[str, str] = {"Content-Length": str(size)}
        if not overwrite:
            headers["If-None-Match"] = "*"
        async with self._archive_client() as c:
            resp = await c.put(url, content=body, headers=headers)
        if resp.status_code in (200, 201, 204):
            return size
        if resp.status_code == 412:
            raise CloudError(f"file exists and overwrite=False: {path}")
        if resp.status_code == 507:
            raise CloudQuotaExceeded(f"quota exceeded writing {path}")
        if resp.status_code == 409:
            raise CloudError(
                f"parent directory missing for {path!r}: mkdir first"
            )
        raise CloudError(
            f"stream_write failed for {path!r}: status={resp.status_code}"
        )

    async def delete(self, path: str) -> None:
        """Delete *path*. ``CloudNotFound`` if it doesn't exist."""
        url = self._dav(path)
        async with self._client() as c:
            resp = await c.delete(url)
        if resp.status_code in (200, 204):
            return
        if resp.status_code == 404:
            raise CloudNotFound(path)
        raise CloudError(
            f"delete failed for {path!r}: status={resp.status_code}"
        )

    async def clean_root(self) -> int:
        """Delete every entry in the user's root folder.

        Used right after provisioning to wipe Nextcloud's default
        skeleton files (Documents/, Photos/, Templates/, Manual.pdf,
        intro.mp4, ...) so a fresh account starts truly empty —
        anything that lands in there afterwards is the user's own.

        Returns the number of entries deleted. Idempotent: a 404
        on individual entries (already gone, or never existed) is
        treated as success.
        """
        try:
            entries = await self.list_dir("")
        except CloudError:
            return 0
        deleted = 0
        for entry in entries:
            try:
                await self.delete(entry.path)
                deleted += 1
            except (CloudNotFound, CloudError):
                # Already gone or transient — keep going.
                continue
        return deleted

    async def stat(self, path: str) -> CloudFile:
        """Stat a single entry (file or directory). Used by the
        archive tools to tell a file from a folder before recursion."""
        url = self._dav(path)
        propfind_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
            "<d:prop>"
            "<d:resourcetype/>"
            "<d:getcontentlength/>"
            "<d:getcontenttype/>"
            "</d:prop>"
            "</d:propfind>"
        )
        async with self._client() as c:
            resp = await c.request(
                "PROPFIND",
                url,
                content=propfind_body.encode("utf-8"),
                headers={"Depth": "0", "Content-Type": "application/xml"},
            )
        if resp.status_code == 404:
            raise CloudNotFound(path)
        if resp.status_code != 207:
            raise CloudError(
                f"stat failed for {path!r}: status={resp.status_code}"
            )
        # _parse_propfind skips the queried path itself; pass an empty
        # base so the parser keeps it.
        rows = _parse_propfind(resp.text, base_userid=self._userid, base="\0")
        if not rows:
            raise CloudNotFound(path)
        return rows[0]

    async def list_dir(self, path: str = "") -> list[CloudFile]:
        """List children of *path* (one level deep).

        Empty *path* lists the user's root. Each entry's ``path`` is
        relative to the user's root so callers can pass it back to
        any other op without re-normalising.
        """
        url = self._dav(path)
        propfind_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
            "<d:prop>"
            "<d:resourcetype/>"
            "<d:getcontentlength/>"
            "<d:getlastmodified/>"
            "<d:getcontenttype/>"
            "</d:prop>"
            "</d:propfind>"
        )
        async with self._client() as c:
            resp = await c.request(
                "PROPFIND",
                url,
                content=propfind_body.encode("utf-8"),
                headers={"Depth": "1", "Content-Type": "application/xml"},
            )
        if resp.status_code == 404:
            raise CloudNotFound(path)
        if resp.status_code != 207:
            raise CloudError(
                f"list_dir failed for {path!r}: status={resp.status_code}"
            )
        return _parse_propfind(resp.text, base_userid=self._userid, base=path)


# --- response parsing helpers ----------------------------------------------


def _ocs_status_code(resp: httpx.Response) -> int:
    """Pull the OCS ``meta.statuscode`` out of an OCS API response.

    The Nextcloud OCS endpoints return HTTP 200 even on logical errors
    — the actual status lives in the JSON body's ``ocs.meta.statuscode``.
    Returns -1 when the response isn't OCS-shaped (network errors etc.)."""
    if resp.status_code >= 500:
        return -1
    try:
        meta = resp.json().get("ocs", {}).get("meta", {})
        return int(meta.get("statuscode", -1))
    except Exception:
        return -1


def _parse_propfind(
    body: str, *, base_userid: str, base: str
) -> list[CloudFile]:
    """Turn a PROPFIND multistatus XML into :class:`CloudFile` rows.

    Skips the ``self`` entry (PROPFIND always echoes the queried URL
    as the first response) so callers see only children.
    """
    out: list[CloudFile] = []
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise CloudError(f"PROPFIND XML parse error: {exc}") from exc

    base_norm = _normalize_path(base)
    self_href_prefix = f"/remote.php/dav/files/{base_userid}/"

    for resp in root.findall(f"{{{DAV_NS}}}response"):
        href_el = resp.find(f"{{{DAV_NS}}}href")
        if href_el is None or not href_el.text:
            continue
        # ``href`` is URL-encoded — Nextcloud encodes ``/`` as ``%2F``
        # in the path segments only when they contain awkward chars,
        # so simple percent-decoding is enough.
        from urllib.parse import unquote

        href = unquote(href_el.text)
        if not href.startswith("/remote.php/dav/files/"):
            # Some Nextcloud versions return absolute URLs.
            idx = href.find(self_href_prefix)
            if idx == -1:
                continue
            href = href[idx:]
        rel = href[len(self_href_prefix):].rstrip("/")

        if rel == base_norm:
            continue   # self entry

        # Properties are nested under propstat/prop with the OK status.
        size = 0
        last_mod: str | None = None
        mime: str | None = None
        is_dir = False
        for ps in resp.findall(f"{{{DAV_NS}}}propstat"):
            status = ps.find(f"{{{DAV_NS}}}status")
            if status is None or " 200 " not in (status.text or ""):
                continue
            prop = ps.find(f"{{{DAV_NS}}}prop")
            if prop is None:
                continue
            rt = prop.find(f"{{{DAV_NS}}}resourcetype")
            if rt is not None and rt.find(f"{{{DAV_NS}}}collection") is not None:
                is_dir = True
            size_el = prop.find(f"{{{DAV_NS}}}getcontentlength")
            if size_el is not None and size_el.text:
                try:
                    size = int(size_el.text)
                except ValueError:
                    size = 0
            mod_el = prop.find(f"{{{DAV_NS}}}getlastmodified")
            if mod_el is not None and mod_el.text:
                last_mod = mod_el.text.strip()
            mime_el = prop.find(f"{{{DAV_NS}}}getcontenttype")
            if mime_el is not None and mime_el.text:
                mime = mime_el.text.strip()

        out.append(
            CloudFile(
                path=rel, is_dir=is_dir, size=size,
                last_modified=last_mod, mime=mime,
            )
        )

    # Stable order: dirs first, then files alphabetical.
    out.sort(key=lambda f: (not f.is_dir, f.path.lower()))
    return out


__all__ = [
    "CloudError",
    "CloudFile",
    "CloudNotFound",
    "CloudQuotaExceeded",
    "CloudUnavailable",
    "CloudUsage",
    "DEFAULT_TIMEOUT_S",
    "MAX_READ_BYTES",
    "MAX_WRITE_BYTES",
    "NextcloudClient",
    "_generate_password",
    "_normalize_path",
    "_parse_propfind",
    "_userid_for",
]
