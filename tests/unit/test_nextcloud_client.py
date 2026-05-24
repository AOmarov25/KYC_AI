"""Unit tests for the Nextcloud client + provisioning helpers.

The client talks HTTP via httpx.AsyncClient — we use ``httpx.MockTransport``
to intercept requests at the transport boundary, which gives us full
fidelity (auth, headers, body) without spinning up a real server.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from kycai.cloud.nextcloud import (
    CloudError,
    CloudFile,
    CloudNotFound,
    CloudQuotaExceeded,
    CloudUnavailable,
    NextcloudClient,
    _generate_password,
    _normalize_path,
    _parse_propfind,
    _userid_for,
)


# ── helpers ─────────────────────────────────────────────────────────────────


def _client_with_handler(handler):
    """Build a NextcloudClient whose underlying httpx.AsyncClient is
    monkeypatched to use a MockTransport routing through *handler*."""
    nc = NextcloudClient(
        base_url="http://nextcloud",
        username="tg42",
        password="secret",
    )
    transport = httpx.MockTransport(handler)

    def _client_factory():
        return httpx.AsyncClient(
            auth=nc._auth,
            timeout=nc._timeout,
            transport=transport,
            headers={"OCS-APIRequest": "true", "Accept": "application/json"},
        )

    nc._client = _client_factory  # type: ignore[assignment]
    return nc


# ── path normalisation ──────────────────────────────────────────────────────


def test_normalize_strips_leading_slashes_and_collapses() -> None:
    assert _normalize_path("/foo/bar") == "foo/bar"
    assert _normalize_path("foo//bar") == "foo/bar"
    assert _normalize_path("///") == ""
    assert _normalize_path("") == ""
    assert _normalize_path(None) == ""


def test_normalize_rejects_traversal() -> None:
    with pytest.raises(CloudError):
        _normalize_path("../etc/passwd")
    with pytest.raises(CloudError):
        _normalize_path("foo/../bar")


def test_normalize_handles_backslashes() -> None:
    assert _normalize_path("foo\\bar") == "foo/bar"


# ── password generator ─────────────────────────────────────────────────────


def test_generate_password_meets_complexity() -> None:
    for _ in range(50):
        pw = _generate_password()
        assert len(pw) >= 20
        assert any(c.islower() for c in pw)
        assert any(c.isupper() for c in pw)
        assert any(c.isdigit() for c in pw)
        assert any(c in "!@#$%^&*-_=+" for c in pw)


def test_userid_for_is_stable() -> None:
    assert _userid_for(123) == "tg123"
    assert _userid_for(7654321) == "tg7654321"


# ── unavailability paths ───────────────────────────────────────────────────


def test_client_raises_when_base_url_empty() -> None:
    with pytest.raises(CloudUnavailable):
        NextcloudClient(base_url="", username="u", password="p")


def test_client_raises_when_credentials_missing() -> None:
    with pytest.raises(CloudUnavailable):
        NextcloudClient(
            base_url="http://nextcloud", username="", password="p",
        )


# ── provisioning RPCs ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_user_succeeds_on_status_100() -> None:
    """OCS Provisioning ``users`` POST returns HTTP 200 with
    ``meta.statuscode=100`` on success."""
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["body"] = req.read().decode()
        return httpx.Response(
            200,
            json={"ocs": {"meta": {"statuscode": 100}, "data": {"id": "tg42"}}},
        )

    nc = _client_with_handler(handler)
    await nc.create_user(userid="tg42", password="pw", quota_bytes=1024)
    assert "ocs/v2.php/cloud/users" in seen["url"]
    assert "userid=tg42" in seen["body"]
    assert "quota=1024" in seen["body"]


@pytest.mark.asyncio
async def test_create_user_raises_on_arbitrary_failure() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ocs": {"meta": {"statuscode": 996, "message": "internal"}}},
        )

    nc = _client_with_handler(handler)
    with pytest.raises(CloudError):
        await nc.create_user(userid="tg42", password="pw", quota_bytes=1024)


@pytest.mark.asyncio
async def test_create_user_idempotent_on_already_exists() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ocs": {"meta": {"statuscode": 102, "message": "exists"}}},
        )

    nc = _client_with_handler(handler)
    await nc.create_user(userid="tg42", password="pw", quota_bytes=1024)


@pytest.mark.asyncio
async def test_set_user_quota_uses_put_with_quota_key() -> None:
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["method"] = req.method
        seen["body"] = req.read().decode()
        return httpx.Response(
            200, json={"ocs": {"meta": {"statuscode": 100}}}
        )

    nc = _client_with_handler(handler)
    await nc.set_user_quota(userid="tg42", quota_bytes=2_147_483_648)
    assert seen["method"] == "PUT"
    assert "key=quota" in seen["body"]
    assert "value=2147483648" in seen["body"]


@pytest.mark.asyncio
async def test_get_usage_parses_ocs_quota_block() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ocs": {
                    "meta": {"statuscode": 100},
                    "data": {
                        "quota": {
                            "used": 1000,
                            "total": 2_147_483_648,
                            "free": 2_147_482_648,
                        }
                    },
                }
            },
        )

    nc = _client_with_handler(handler)
    usage = await nc.get_usage()
    assert usage.used_bytes == 1000
    assert usage.quota_bytes == 2_147_483_648
    assert usage.free_bytes == 2_147_482_648


# ── WebDAV file ops ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_write_round_trips_payload() -> None:
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["method"] = req.method
        seen["url"] = str(req.url)
        seen["body"] = req.read()
        return httpx.Response(201)

    nc = _client_with_handler(handler)
    await nc.write("notes/hello.txt", b"hi there")
    assert seen["method"] == "PUT"
    assert "/remote.php/dav/files/tg42/notes/hello.txt" in seen["url"]
    assert seen["body"] == b"hi there"


@pytest.mark.asyncio
async def test_write_raises_quota_exceeded_on_507() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(507)

    nc = _client_with_handler(handler)
    with pytest.raises(CloudQuotaExceeded):
        await nc.write("big.bin", b"x" * 10)


@pytest.mark.asyncio
async def test_write_caps_oversized_payload_client_side() -> None:
    nc = _client_with_handler(lambda r: httpx.Response(201))
    with pytest.raises(CloudError):
        await nc.write("x.bin", b"x" * (60 * 1024 * 1024))


@pytest.mark.asyncio
async def test_read_returns_bytes_on_success() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "HEAD":
            return httpx.Response(200, headers={"Content-Length": "5"})
        return httpx.Response(200, content=b"hello")

    nc = _client_with_handler(handler)
    out = await nc.read("greeting.txt")
    assert out == b"hello"


@pytest.mark.asyncio
async def test_read_raises_not_found_on_404() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    nc = _client_with_handler(handler)
    with pytest.raises(CloudNotFound):
        await nc.read("missing.txt")


@pytest.mark.asyncio
async def test_read_caps_oversize_via_head() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "HEAD":
            return httpx.Response(
                200, headers={"Content-Length": str(60 * 1024 * 1024)}
            )
        return httpx.Response(200, content=b"")

    nc = _client_with_handler(handler)
    with pytest.raises(CloudError):
        await nc.read("huge.bin")


@pytest.mark.asyncio
async def test_delete_404_raises_not_found() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    nc = _client_with_handler(handler)
    with pytest.raises(CloudNotFound):
        await nc.delete("missing.txt")


@pytest.mark.asyncio
async def test_delete_204_succeeds() -> None:
    nc = _client_with_handler(lambda r: httpx.Response(204))
    await nc.delete("doomed.txt")


@pytest.mark.asyncio
async def test_mkdir_idempotent_on_405_and_409() -> None:
    for code in (201, 405, 409):
        nc = _client_with_handler(lambda r, c=code: httpx.Response(c))
        await nc.mkdir("folder")


# ── PROPFIND parsing ────────────────────────────────────────────────────────


_PROPFIND_BODY = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">
  <d:response>
    <d:href>/remote.php/dav/files/tg42/</d:href>
    <d:propstat>
      <d:prop>
        <d:resourcetype><d:collection/></d:resourcetype>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/files/tg42/notes.txt</d:href>
    <d:propstat>
      <d:prop>
        <d:resourcetype/>
        <d:getcontentlength>42</d:getcontentlength>
        <d:getlastmodified>Wed, 23 Apr 2026 10:00:00 GMT</d:getlastmodified>
        <d:getcontenttype>text/plain</d:getcontenttype>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/remote.php/dav/files/tg42/folder/</d:href>
    <d:propstat>
      <d:prop>
        <d:resourcetype><d:collection/></d:resourcetype>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>
"""


def test_propfind_parser_skips_self_returns_children() -> None:
    rows = _parse_propfind(_PROPFIND_BODY, base_userid="tg42", base="")
    assert len(rows) == 2
    by_path = {r.path: r for r in rows}
    assert by_path["folder"].is_dir is True
    assert by_path["notes.txt"].is_dir is False
    assert by_path["notes.txt"].size == 42
    assert by_path["notes.txt"].mime == "text/plain"


def test_propfind_parser_sorts_dirs_before_files() -> None:
    rows = _parse_propfind(_PROPFIND_BODY, base_userid="tg42", base="")
    assert rows[0].is_dir is True
    assert rows[1].is_dir is False


@pytest.mark.asyncio
async def test_list_dir_round_trip() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "PROPFIND"
        assert req.headers["Depth"] == "1"
        return httpx.Response(207, content=_PROPFIND_BODY.encode())

    nc = _client_with_handler(handler)
    entries = await nc.list_dir("")
    assert len(entries) == 2


# ── provisioning higher-level ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ensure_provisioned_reuses_existing_credentials() -> None:
    """When the user already has nextcloud_username + encrypted password,
    ``ensure_provisioned`` decrypts and returns without an API call."""
    from cryptography.fernet import Fernet

    from kycai.cloud.provisioning import ensure_provisioned
    from kycai.crypto.tokens import encrypt_token

    fernet_key = Fernet.generate_key()
    user = MagicMock()
    user.telegram_id = 42
    user.nextcloud_username = "tg42"
    user.nextcloud_password_enc = encrypt_token(
        "stored-password", fernet_key
    ).decode()
    user.nextcloud_provisioned_at = "2026-04-25T00:00:00Z"

    settings = MagicMock()
    settings.nextcloud_admin_user = "admin"
    settings.nextcloud_admin_password = "adminpw"
    settings.token_encryption_key = fernet_key.decode()
    settings.nextcloud_url = "http://nextcloud"
    settings.nextcloud_default_quota_bytes = 2_147_483_648

    session = MagicMock()
    session.commit = AsyncMock()

    creds = await ensure_provisioned(
        session=session, user=user, plan="enterprise", settings=settings,
    )
    assert creds == ("tg42", "stored-password")
    # No commit needed when nothing changed.
    session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_ensure_provisioned_returns_none_for_ineligible_plan() -> None:
    from kycai.cloud.provisioning import ensure_provisioned

    settings = MagicMock()
    user = MagicMock()
    session = MagicMock()
    out = await ensure_provisioned(
        session=session, user=user, plan="free", settings=settings,
    )
    assert out is None


def test_is_eligible_only_for_enterprise_and_admin() -> None:
    from kycai.cloud.provisioning import is_eligible

    assert is_eligible("enterprise") is True
    assert is_eligible("admin") is True
    assert is_eligible("pro") is False
    assert is_eligible("free") is False
    assert is_eligible("unknown") is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
