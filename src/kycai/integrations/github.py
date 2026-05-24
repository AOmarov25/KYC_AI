"""GitHub adapter — collab class.

Unlike storage providers, GitHub doesn't fit the
``list_resources / read_resource / write_resource`` storage shape
cleanly:

* "List" returns *repositories*, not files.
* "Read" needs ``(owner, repo, path, ref)`` rather than a single id.
* "Write" must always go through a PR — never push direct to the
  default branch.  That's a hard guard at this layer.

So we implement the generic protocol minimally (``list_resources`` →
the user's repos, ``read_resource`` → top-level README of a repo by
id) and expose richer specialized operations the LLM tools call into:

* ``list_repos`` — the user's repos with read access.
* ``read_file(owner, repo, path, ref)`` — file content from blob.
* ``write_file_via_pr(owner, repo, path, content, base_branch,
  new_branch, commit_message, pr_title, pr_body)`` — full
  branch-create + commit + open-PR workflow.
* ``create_issue(owner, repo, title, body, labels)``.
* ``list_pulls(owner, repo, state)``.
* ``comment_pr(owner, repo, pr_number, body)``.

API base: ``https://api.github.com``.  Auth: ``Authorization:
Bearer <token>``.  Versioning header: ``X-GitHub-Api-Version: 2022-11-28``.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from kycai.integrations._http_util import (
    DEFAULT_TIMEOUT,
    INLINE_TEXT_MAX_BYTES,
    maybe_text,
    raise_on_error,
)
from kycai.integrations.provider_base import (
    CloudFile,
    CloudReadResult,
    CloudUsage,
    IntegrationError,
    IntegrationUnavailable,
    ProviderKind,
    register_provider,
)
from kycai.integrations.provider_configs import ProviderConfig


_API = "https://api.github.com"
_PROVIDER_DISPLAY = "GitHub"
_API_VERSION = "2022-11-28"


class GitHubProtectedBranchError(IntegrationError):
    """The caller tried to write directly to a default / protected
    branch.  V1 hard rule: writes go through a PR only."""


@dataclass(frozen=True)
class GitHubRepo:
    full_name: str  # "owner/repo"
    default_branch: str
    private: bool
    description: str | None
    html_url: str


@dataclass(frozen=True)
class GitHubPullRequest:
    number: int
    title: str
    state: str
    html_url: str
    head_branch: str
    base_branch: str


@register_provider
class GitHubAdapter:
    provider: str = "github"
    kind: ProviderKind = "collab"
    scopes: tuple[str, ...] = ("repo", "read:user")

    def __init__(
        self,
        *,
        access_token: str,
        config: ProviderConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._http = http_client
        self._access_token = access_token

    # ------------------ generic CloudIntegration ----------------------------

    async def list_resources(
        self, parent_id: str | None = None, *, limit: int = 100
    ) -> list[CloudFile]:
        """Generic "list" surface returns the user's repos as
        ``CloudFile`` rows so the abstraction stays consistent.  Use
        ``list_repos`` for the richer typed surface."""
        repos = await self.list_repos(limit=limit)
        return [
            CloudFile(
                id=r.full_name,
                name=r.full_name,
                path=None,
                size_bytes=None,
                mime_type=None,
                is_folder=True,  # treat repos as folders in the abstract
                modified_at=None,
                web_url=r.html_url,
            )
            for r in repos
        ]

    async def read_resource(self, resource_id: str) -> CloudReadResult:
        """``resource_id`` is ``owner/repo`` — returns the repo's
        README at the default branch.  More specific paths use the
        dedicated ``read_file`` method."""
        if "/" not in resource_id:
            raise IntegrationError(
                f"github resource_id must be 'owner/repo', got {resource_id!r}"
            )
        owner, repo = resource_id.split("/", 1)
        # Get repo metadata for default branch + html_url.
        meta = await self._get_json(f"{_API}/repos/{owner}/{repo}")
        try:
            text, encoded_url = await self._fetch_readme(
                owner=owner, repo=repo
            )
        except IntegrationError:
            text = None
            encoded_url = meta.get("html_url")
        return CloudReadResult(
            file=CloudFile(
                id=resource_id,
                name=meta.get("full_name", resource_id),
                path=None,
                size_bytes=None,
                mime_type="text/markdown" if text else None,
                is_folder=True,
                modified_at=_iso_to_dt(meta.get("updated_at")),
                web_url=meta.get("html_url"),
            ),
            text=text,
            binary_url=encoded_url if text is None else None,
        )

    async def write_resource(self, **_: Any) -> CloudFile:
        raise NotImplementedError(
            "GitHub uses specialized tools — call write_file_via_pr "
            "instead of write_resource"
        )

    async def search(
        self, query: str, *, limit: int = 20
    ) -> list[CloudFile]:
        """Search across the user's accessible code via GitHub's
        ``/search/code`` endpoint.  Limited by GitHub to 1000 results
        across all pages."""
        params = {"q": query, "per_page": str(max(1, min(limit, 100)))}
        data = await self._get_json(
            f"{_API}/search/code",
            params=params,
            headers={"Accept": "application/vnd.github.text-match+json"},
        )
        out: list[CloudFile] = []
        for item in data.get("items", [])[:limit]:
            out.append(
                CloudFile(
                    id=f"{item['repository']['full_name']}/{item['path']}",
                    name=item.get("name", item.get("path", "")),
                    path=item.get("path"),
                    size_bytes=None,
                    mime_type=None,
                    is_folder=False,
                    modified_at=None,
                    web_url=item.get("html_url"),
                )
            )
        return out

    async def get_usage(self) -> CloudUsage:
        """GitHub has no per-account quota relevant to V1 — return
        empty usage."""
        return CloudUsage()

    # ------------------ specialised collab API ----------------------------

    async def list_repos(
        self,
        *,
        visibility: str = "all",
        affiliation: str = "owner,collaborator",
        limit: int = 100,
    ) -> list[GitHubRepo]:
        params = {
            "visibility": visibility,
            "affiliation": affiliation,
            "per_page": str(max(1, min(limit, 100))),
            "sort": "updated",
        }
        data = await self._get_json(f"{_API}/user/repos", params=params)
        return [
            GitHubRepo(
                full_name=r["full_name"],
                default_branch=r["default_branch"],
                private=bool(r["private"]),
                description=r.get("description"),
                html_url=r["html_url"],
            )
            for r in data
        ]

    async def read_file(
        self,
        *,
        owner: str,
        repo: str,
        path: str,
        ref: str | None = None,
    ) -> CloudReadResult:
        """Fetch ``path`` from ``owner/repo``.  Default branch when
        ``ref`` is ``None``.  Returns inline text for textual files
        ≤10MB, otherwise the HTML view URL as ``binary_url``."""
        params = {"ref": ref} if ref else None
        data = await self._get_json(
            f"{_API}/repos/{owner}/{repo}/contents/{path}",
            params=params,
        )
        size = int(data.get("size", 0))
        encoding = data.get("encoding")
        b64 = data.get("content")
        content: bytes = b""
        if encoding == "base64" and b64:
            try:
                content = base64.b64decode(b64)
            except (ValueError, TypeError):
                content = b""
        cloud_file = CloudFile(
            id=f"{owner}/{repo}/{path}",
            name=data.get("name", path),
            path=path,
            size_bytes=size,
            mime_type=None,
            is_folder=False,
            modified_at=None,
            web_url=data.get("html_url"),
        )
        if size > INLINE_TEXT_MAX_BYTES:
            return CloudReadResult(
                file=cloud_file, text=None, binary_url=cloud_file.web_url
            )
        text = maybe_text(content, _sniff_mime_from_path(path))
        return CloudReadResult(
            file=cloud_file,
            text=text,
            binary_url=cloud_file.web_url if text is None else None,
        )

    async def write_file_via_pr(
        self,
        *,
        owner: str,
        repo: str,
        path: str,
        content: str,
        new_branch: str,
        commit_message: str,
        pr_title: str,
        pr_body: str | None = None,
        base_branch: str | None = None,
    ) -> dict[str, Any]:
        """Create a branch + commit a file + open a PR back to the
        default branch.  V1 NEVER pushes to the default branch directly
        — passing the default branch as ``new_branch`` raises
        ``GitHubProtectedBranchError``."""
        meta = await self._get_json(f"{_API}/repos/{owner}/{repo}")
        default = meta["default_branch"]
        base = base_branch or default

        if new_branch == default:
            raise GitHubProtectedBranchError(
                f"Refusing to push to '{default}' on {owner}/{repo} — "
                f"choose a different new_branch."
            )

        # 1) Resolve base SHA.
        ref = await self._get_json(
            f"{_API}/repos/{owner}/{repo}/git/refs/heads/{base}"
        )
        base_sha = ref["object"]["sha"]

        # 2) Create the new branch (idempotent: ignore 422 if already
        # exists).  GitHub returns 201 on create.
        await self._post_json(
            f"{_API}/repos/{owner}/{repo}/git/refs",
            json={
                "ref": f"refs/heads/{new_branch}",
                "sha": base_sha,
            },
            allow_4xx_codes={422},
        )

        # 3) Check if the file already exists on the new branch to get
        # its sha (required for updates).
        sha_param: str | None = None
        try:
            existing = await self._get_json(
                f"{_API}/repos/{owner}/{repo}/contents/{path}",
                params={"ref": new_branch},
            )
            sha_param = existing.get("sha")
        except IntegrationError:
            sha_param = None  # file is new

        # 4) PUT contents — create or update on the branch.
        put_body: dict[str, Any] = {
            "message": commit_message,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": new_branch,
        }
        if sha_param:
            put_body["sha"] = sha_param

        commit_data = await self._put_json(
            f"{_API}/repos/{owner}/{repo}/contents/{path}",
            json=put_body,
        )

        # 5) Open the PR.
        pr = await self._post_json(
            f"{_API}/repos/{owner}/{repo}/pulls",
            json={
                "title": pr_title,
                "body": pr_body or "",
                "head": new_branch,
                "base": default,
            },
        )

        return {
            "pr_number": pr["number"],
            "pr_url": pr["html_url"],
            "branch": new_branch,
            "commit_sha": commit_data.get("commit", {}).get("sha"),
            "default_branch": default,
        }

    async def create_issue(
        self,
        *,
        owner: str,
        repo: str,
        title: str,
        body: str | None = None,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": title}
        if body:
            payload["body"] = body
        if labels:
            payload["labels"] = labels
        data = await self._post_json(
            f"{_API}/repos/{owner}/{repo}/issues", json=payload
        )
        return {
            "number": data["number"],
            "url": data["html_url"],
            "state": data["state"],
        }

    async def list_pulls(
        self,
        *,
        owner: str,
        repo: str,
        state: str = "open",
        limit: int = 30,
    ) -> list[GitHubPullRequest]:
        data = await self._get_json(
            f"{_API}/repos/{owner}/{repo}/pulls",
            params={
                "state": state,
                "per_page": str(max(1, min(limit, 100))),
                "sort": "updated",
                "direction": "desc",
            },
        )
        return [
            GitHubPullRequest(
                number=pr["number"],
                title=pr["title"],
                state=pr["state"],
                html_url=pr["html_url"],
                head_branch=pr["head"]["ref"],
                base_branch=pr["base"]["ref"],
            )
            for pr in data
        ]

    async def comment_pr(
        self,
        *,
        owner: str,
        repo: str,
        pr_number: int,
        body: str,
    ) -> dict[str, Any]:
        # PR comments are issue comments on the PR's number.
        data = await self._post_json(
            f"{_API}/repos/{owner}/{repo}/issues/{pr_number}/comments",
            json={"body": body},
        )
        return {"id": data["id"], "url": data["html_url"]}

    @classmethod
    async def fetch_account_info(
        cls,
        *,
        access_token: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> tuple[str, str | None]:
        client = http_client or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = http_client is None
        try:
            resp = await client.get(
                f"{_API}/user",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": _API_VERSION,
                },
            )
        finally:
            if close_after:
                await client.aclose()
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        data = resp.json()
        return str(data.get("id", "")), data.get("login")

    # ------------------ internals ----------------------------------------

    def _default_headers(
        self, extra: dict[str, str] | None = None
    ) -> dict[str, str]:
        h = {
            "Authorization": f"Bearer {self._access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": _API_VERSION,
        }
        if extra:
            h.update(extra)
        return h

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
        allow_4xx_codes: set[int] | None = None,
    ) -> httpx.Response:
        client = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        close_after = self._http is None
        try:
            resp = await client.request(
                method,
                url,
                params=params,
                json=json,
                headers=self._default_headers(headers),
            )
        finally:
            if close_after:
                await client.aclose()
        if allow_4xx_codes and resp.status_code in allow_4xx_codes:
            return resp
        raise_on_error(resp, provider_display=_PROVIDER_DISPLAY)
        return resp

    async def _get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | list[Any]:
        resp = await self._request("GET", url, params=params, headers=headers)
        return resp.json()

    async def _post_json(
        self,
        url: str,
        *,
        json: Any,
        allow_4xx_codes: set[int] | None = None,
    ) -> dict[str, Any]:
        resp = await self._request(
            "POST", url, json=json, allow_4xx_codes=allow_4xx_codes
        )
        if resp.status_code < 400 and resp.content:
            return resp.json()
        return {}

    async def _put_json(self, url: str, *, json: Any) -> dict[str, Any]:
        resp = await self._request("PUT", url, json=json)
        return resp.json() if resp.content else {}

    async def _fetch_readme(
        self, *, owner: str, repo: str
    ) -> tuple[str | None, str | None]:
        data = await self._get_json(
            f"{_API}/repos/{owner}/{repo}/readme",
        )
        b64 = data.get("content") if isinstance(data, dict) else None
        if not b64:
            return None, data.get("html_url") if isinstance(data, dict) else None
        try:
            decoded = base64.b64decode(b64).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            decoded = None
        return decoded, data.get("html_url") if isinstance(data, dict) else None


# ----------------------------- helpers -------------------------------------


def _iso_to_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _sniff_mime_from_path(path: str) -> str:
    lower = path.lower()
    if lower.endswith(".md"):
        return "text/markdown"
    if lower.endswith(".py"):
        return "text/x-python"
    if lower.endswith(".js") or lower.endswith(".ts"):
        return "application/javascript"
    if lower.endswith(".json"):
        return "application/json"
    if lower.endswith(".html"):
        return "text/html"
    if lower.endswith(".yaml") or lower.endswith(".yml"):
        return "application/x-yaml"
    if lower.endswith(".txt"):
        return "text/plain"
    return "text/plain"
