"""Tests for ``kycai.integrations.github.GitHubAdapter``."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from kycai.integrations.github import (
    GitHubAdapter,
    GitHubProtectedBranchError,
)
from kycai.integrations.provider_base import (
    IntegrationError,
    IntegrationUnavailable,
)
from kycai.integrations.provider_configs import get_provider_config


def _adapter(client: httpx.AsyncClient) -> GitHubAdapter:
    return GitHubAdapter(
        access_token="gh_pat",
        config=get_provider_config("github"),
        http_client=client,
    )


def _c(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ----------------------------- list / read --------------------------------


@pytest.mark.asyncio
async def test_list_repos() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/user/repos"
        return httpx.Response(
            200,
            json=[
                {
                    "full_name": "alice/foo",
                    "default_branch": "main",
                    "private": False,
                    "description": "hello",
                    "html_url": "https://github.com/alice/foo",
                },
                {
                    "full_name": "alice/bar",
                    "default_branch": "master",
                    "private": True,
                    "description": None,
                    "html_url": "https://github.com/alice/bar",
                },
            ],
        )

    async with _c(handler) as c:
        repos = await _adapter(c).list_repos()
    assert len(repos) == 2
    assert repos[0].full_name == "alice/foo"
    assert repos[1].private is True


@pytest.mark.asyncio
async def test_read_file_inline() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/repos/alice/foo/contents/README.md"
        return httpx.Response(
            200,
            json={
                "name": "README.md",
                "size": 11,
                "encoding": "base64",
                "content": base64.b64encode(b"hello world").decode("ascii"),
                "html_url": "https://github.com/alice/foo/blob/main/README.md",
            },
        )

    async with _c(handler) as c:
        result = await _adapter(c).read_file(
            owner="alice", repo="foo", path="README.md"
        )
    assert result.text == "hello world"


# ----------------------------- write via PR -------------------------------


@pytest.mark.asyncio
async def test_write_file_via_pr_happy_path() -> None:
    calls: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        path = req.url.path
        if path == "/repos/alice/foo" and req.method == "GET":
            return httpx.Response(
                200,
                json={"full_name": "alice/foo", "default_branch": "main"},
            )
        if path == "/repos/alice/foo/git/refs/heads/main":
            return httpx.Response(
                200, json={"object": {"sha": "abc123"}}
            )
        if path == "/repos/alice/foo/git/refs" and req.method == "POST":
            body = json.loads(req.content.decode())
            assert body["ref"] == "refs/heads/feature/x"
            assert body["sha"] == "abc123"
            return httpx.Response(201, json={"ref": "refs/heads/feature/x"})
        if (
            path == "/repos/alice/foo/contents/README.md"
            and req.method == "GET"
        ):
            # file doesn't exist on the new branch → 404
            return httpx.Response(
                404, json={"message": "Not Found"}
            )
        if (
            path == "/repos/alice/foo/contents/README.md"
            and req.method == "PUT"
        ):
            body = json.loads(req.content.decode())
            assert body["branch"] == "feature/x"
            assert body["message"] == "doc tweak"
            return httpx.Response(
                200, json={"commit": {"sha": "def456"}}
            )
        if path == "/repos/alice/foo/pulls" and req.method == "POST":
            body = json.loads(req.content.decode())
            assert body["head"] == "feature/x"
            assert body["base"] == "main"
            return httpx.Response(
                201,
                json={
                    "number": 42,
                    "html_url": "https://github.com/alice/foo/pull/42",
                },
            )
        pytest.fail(f"unexpected call: {req.method} {path}")
        return httpx.Response(500)

    async with _c(handler) as c:
        out = await _adapter(c).write_file_via_pr(
            owner="alice",
            repo="foo",
            path="README.md",
            content="new content",
            new_branch="feature/x",
            commit_message="doc tweak",
            pr_title="Tweak README",
            pr_body="Small fix.",
        )
    assert out["pr_number"] == 42
    assert out["branch"] == "feature/x"
    assert out["default_branch"] == "main"


@pytest.mark.asyncio
async def test_write_to_default_branch_refused() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/alice/foo":
            return httpx.Response(
                200, json={"default_branch": "main", "full_name": "alice/foo"}
            )
        pytest.fail("should refuse before any further calls")
        return httpx.Response(500)

    async with _c(handler) as c:
        with pytest.raises(GitHubProtectedBranchError):
            await _adapter(c).write_file_via_pr(
                owner="alice",
                repo="foo",
                path="README.md",
                content="x",
                new_branch="main",  # ← matches default → refused
                commit_message="x",
                pr_title="x",
            )


# ----------------------------- issues / PRs -------------------------------


@pytest.mark.asyncio
async def test_create_issue() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/repos/alice/foo/issues"
        body = json.loads(req.content.decode())
        assert body["title"] == "Bug"
        assert body["labels"] == ["bug"]
        return httpx.Response(
            201,
            json={
                "number": 7,
                "html_url": "https://github.com/alice/foo/issues/7",
                "state": "open",
            },
        )

    async with _c(handler) as c:
        out = await _adapter(c).create_issue(
            owner="alice", repo="foo", title="Bug", labels=["bug"]
        )
    assert out["number"] == 7


@pytest.mark.asyncio
async def test_list_pulls() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "number": 1,
                    "title": "Fix",
                    "state": "open",
                    "html_url": "https://github.com/alice/foo/pull/1",
                    "head": {"ref": "feature/x"},
                    "base": {"ref": "main"},
                }
            ],
        )

    async with _c(handler) as c:
        prs = await _adapter(c).list_pulls(owner="alice", repo="foo")
    assert prs[0].number == 1
    assert prs[0].head_branch == "feature/x"


@pytest.mark.asyncio
async def test_comment_pr() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/repos/alice/foo/issues/42/comments"
        body = json.loads(req.content.decode())
        assert body["body"] == "lgtm"
        return httpx.Response(
            201,
            json={
                "id": 999,
                "html_url": "https://github.com/alice/foo/pull/42#comment",
            },
        )

    async with _c(handler) as c:
        out = await _adapter(c).comment_pr(
            owner="alice", repo="foo", pr_number=42, body="lgtm"
        )
    assert out["id"] == 999


# ----------------------------- generic protocol ---------------------------


@pytest.mark.asyncio
async def test_write_resource_raises_not_implemented() -> None:
    async with _c(lambda req: httpx.Response(500)) as c:
        with pytest.raises(NotImplementedError):
            await _adapter(c).write_resource(
                parent_id="x", name="y", content=b"z"
            )


@pytest.mark.asyncio
async def test_fetch_account_info() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/user"
        return httpx.Response(
            200, json={"id": 12345, "login": "alice"}
        )

    async with _c(handler) as c:
        sub, label = await GitHubAdapter.fetch_account_info(
            access_token="x", http_client=c
        )
    assert sub == "12345"
    assert label == "alice"


@pytest.mark.asyncio
async def test_401_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"message": "Bad credentials"},
        )

    async with _c(handler) as c:
        with pytest.raises(IntegrationUnavailable):
            await _adapter(c).list_repos()


def test_adapter_registered() -> None:
    from kycai.integrations.provider_base import get_provider_class
    assert get_provider_class("github") is GitHubAdapter
