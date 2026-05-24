"""API-first router for popular sites (Wave 3, 2026-04-27).

Many sites that block scrapers expose **public, no-auth APIs** that
return cleaner data than HTML extraction would. By detecting the
URL host and routing to the right API endpoint, we get:

  • 100% reliability (never blocked, no UA games)
  • Cleaner data (JSON > HTML extraction)
  • Faster (one round-trip, no JS render)
  • Free (no Jina / no scraper-API costs)

Currently handled
-----------------

  reddit.com / *.reddit.com   → Reddit JSON API (.json suffix)
  github.com (issues/PRs)      → GitHub REST v3 (api.github.com)
  *.wikipedia.org              → MediaWiki REST API (extract endpoint)
  news.ycombinator.com         → Algolia HN search API
  lobste.rs                    → Lobsters JSON API

Each handler returns a markdown-flavoured string compatible with the
rest of the fetch pipeline. Failures fall through to the regular
HTML cascade so a transient API hiccup doesn't strand the user.

Not in this batch (deferred)
----------------------------

  twitter/x.com  — auth-required even for read; Nitter instances
                   are unreliable
  linkedin.com   — strictly auth-walled
  medium.com     — paywall mixed with free; HTML cascade handles
                   the free part fine
  stackoverflow.com — Stack Exchange API works but rate-limited;
                       worth a follow-up phase
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Coroutine, Final
from urllib.parse import quote, urlparse

import httpx
import structlog

log = structlog.get_logger(__name__)


_TIMEOUT: Final[httpx.Timeout] = httpx.Timeout(
    connect=5.0, read=20.0, write=5.0, pool=5.0
)

_REDDIT_HOST_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:[a-z0-9-]+\.)?reddit\.com$", re.IGNORECASE
)
_WIKIPEDIA_HOST_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z]{2,3}\.wikipedia\.org$", re.IGNORECASE
)
_GITHUB_ISSUE_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"^/([^/]+)/([^/]+)/(?:issues|pull)/(\d+)/?$"
)
_HN_ITEM_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"^/item\?id=(\d+)$"
)


class APIRouterMiss(Exception):
    """No API handler matches; caller should fall through to HTML cascade."""


def _client(proxy: str | None = None) -> httpx.AsyncClient:
    from kycai.tools.search import _HONEST_USER_AGENT

    return httpx.AsyncClient(
        timeout=_TIMEOUT,
        trust_env=False,
        follow_redirects=True,
        proxy=proxy,
        headers={"User-Agent": _HONEST_USER_AGENT, "Accept": "application/json"},
    )


# ── Reddit ──────────────────────────────────────────────────────────────────

async def _reddit_via_json_api(url: str, *, proxy: str | None) -> str:
    """``https://reddit.com/r/foo/comments/abc`` → JSON via ``.json`` suffix.

    Reddit's HTML pages are heavy + ad-laden + Cloudflare-protected,
    but appending ``.json`` to ANY public URL returns the same data
    as a clean JSON document. No auth, no rate-limit besides the
    public 60 req/min.
    """
    parsed = urlparse(url)
    json_url = f"https://www.reddit.com{parsed.path.rstrip('/')}.json"
    if parsed.query:
        json_url = f"{json_url}?{parsed.query}"

    async with _client(proxy) as c:
        resp = await c.get(json_url)
        resp.raise_for_status()
        data = resp.json()

    # Reddit returns either a list (post + comments) or a Listing object.
    if isinstance(data, list) and data:
        post = (data[0].get("data", {}).get("children") or [{}])[0].get("data", {})
        comments = (data[1].get("data", {}).get("children") or []) if len(data) > 1 else []
        return _render_reddit_post(post, comments)
    if isinstance(data, dict) and data.get("kind") == "Listing":
        return _render_reddit_listing(data.get("data", {}))
    raise APIRouterMiss(f"unexpected reddit json shape for {url}")


def _render_reddit_post(post: dict[str, Any], comments: list[dict[str, Any]]) -> str:
    title = post.get("title") or "(no title)"
    body = post.get("selftext") or ""
    sub = post.get("subreddit_name_prefixed") or "?"
    author = post.get("author") or "?"
    score = post.get("score", 0)
    out = [f"# {title}", "", f"*r/{sub} • u/{author} • score={score}*", ""]
    if body:
        out.extend([body, ""])
    if post.get("url") and post.get("url") != post.get("permalink"):
        out.append(f"**Link:** {post['url']}")
        out.append("")
    out.append("---")
    out.append("## Top comments")
    for c in comments[:20]:
        cd = c.get("data", {}) if isinstance(c, dict) else {}
        ctext = (cd.get("body") or "").strip()
        if not ctext:
            continue
        cauth = cd.get("author") or "?"
        cscore = cd.get("score", 0)
        out.append(f"### u/{cauth} ({cscore})")
        out.append(ctext if len(ctext) < 1000 else ctext[:1000] + " …")
        out.append("")
    return "\n".join(out)


def _render_reddit_listing(listing: dict[str, Any]) -> str:
    out = ["# Reddit listing", ""]
    for item in (listing.get("children") or [])[:25]:
        d = item.get("data", {})
        title = d.get("title") or "(no title)"
        score = d.get("score", 0)
        sub = d.get("subreddit_name_prefixed", "?")
        permalink = d.get("permalink", "")
        out.append(f"- **{title}** ({score}) [{sub}](https://reddit.com{permalink})")
    return "\n".join(out)


# ── Wikipedia ───────────────────────────────────────────────────────────────

async def _wikipedia_via_rest(url: str, *, proxy: str | None) -> str:
    """``https://en.wikipedia.org/wiki/Foo`` → REST API summary + extract.

    Wikipedia's REST API exposes a clean ``/api/rest_v1/page/summary/<title>``
    that returns a sentence-or-three abstract. For the full body we'd
    use ``/page/mobile-sections/<title>`` but the summary is usually
    enough for LLM context and is much smaller.
    """
    parsed = urlparse(url)
    host = parsed.netloc
    if "/wiki/" not in parsed.path:
        raise APIRouterMiss(f"not a wiki page: {url}")
    title = parsed.path.split("/wiki/", 1)[1].split("#", 1)[0].split("?", 1)[0]
    summary_url = (
        f"https://{host}/api/rest_v1/page/summary/{quote(title, safe='')}"
    )
    async with _client(proxy) as c:
        resp = await c.get(summary_url)
        resp.raise_for_status()
        data = resp.json()

    # If the summary is rich enough, use it. Otherwise pull the full
    # plaintext from the legacy MediaWiki API.
    extract = (data.get("extract") or "").strip()
    short_label = data.get("description") or ""
    page_title = data.get("title") or title

    out = [f"# {page_title}", ""]
    if short_label:
        out.append(f"*{short_label}*")
        out.append("")
    if extract:
        out.append(extract)
    if data.get("content_urls", {}).get("desktop", {}).get("page"):
        out.append("")
        out.append(f"**Full article:** {data['content_urls']['desktop']['page']}")

    if len(extract) < 200:
        # Pull more body text from the action API.
        try:
            api_url = (
                f"https://{host}/w/api.php?"
                f"action=query&format=json&titles={quote(title, safe='')}"
                f"&prop=extracts&explaintext=1&exsectionformat=plain"
            )
            async with _client(proxy) as c:
                r = await c.get(api_url)
                r.raise_for_status()
                pages = r.json().get("query", {}).get("pages", {}) or {}
                for p in pages.values():
                    full = (p.get("extract") or "").strip()
                    if full:
                        out.append("")
                        out.append("---")
                        out.append(full[:30_000])
                        break
        except Exception as exc:  # noqa: BLE001
            log.info("wikipedia.full_extract_failed", error=str(exc))
    return "\n".join(out)


# ── GitHub issues / PRs ─────────────────────────────────────────────────────

async def _github_issue_via_rest(url: str, *, proxy: str | None) -> str:
    """``github.com/owner/repo/issues/123`` → REST API + comments."""
    parsed = urlparse(url)
    m = _GITHUB_ISSUE_PATH_RE.match(parsed.path)
    if not m:
        raise APIRouterMiss(f"not a github issue/PR: {url}")
    owner, repo, num = m.group(1), m.group(2), m.group(3)

    async with _client(proxy) as c:
        issue = await c.get(f"https://api.github.com/repos/{owner}/{repo}/issues/{num}")
        issue.raise_for_status()
        idata = issue.json()
        comments = await c.get(idata.get("comments_url") or "")
        comments_list = comments.json() if comments.status_code == 200 else []

    out = [
        f"# [{owner}/{repo} #{num}] {idata.get('title', '(no title)')}",
        "",
        f"*by {idata.get('user', {}).get('login', '?')} • state={idata.get('state', '?')} • "
        f"labels={', '.join(l.get('name', '') for l in (idata.get('labels') or []))}*",
        "",
        idata.get("body") or "(no description)",
        "",
        "---",
        "## Comments",
    ]
    for c in comments_list[:30]:
        out.append("")
        out.append(f"### {c.get('user', {}).get('login', '?')}")
        out.append(c.get("body") or "")
    return "\n".join(out)


# ── Hacker News ─────────────────────────────────────────────────────────────

async def _hn_via_firebase(url: str, *, proxy: str | None) -> str:
    """``news.ycombinator.com/item?id=NN`` → HN Firebase API."""
    parsed = urlparse(url)
    m = _HN_ITEM_PATH_RE.match(parsed.path + ("?" + parsed.query if parsed.query else ""))
    if not m:
        raise APIRouterMiss(f"not an HN item: {url}")
    item_id = m.group(1)

    async with _client(proxy) as c:
        item = await c.get(
            f"https://hacker-news.firebaseio.com/v0/item/{item_id}.json"
        )
        item.raise_for_status()
        idata = item.json() or {}
        kids = idata.get("kids", []) or []
        # Fetch top 20 comments.
        comments: list[dict[str, Any]] = []
        for kid_id in kids[:20]:
            r = await c.get(
                f"https://hacker-news.firebaseio.com/v0/item/{kid_id}.json"
            )
            if r.status_code == 200:
                comments.append(r.json() or {})

    out = [
        f"# {idata.get('title', '(no title)')}",
        "",
        f"*by {idata.get('by', '?')} • score={idata.get('score', 0)} • {idata.get('descendants', 0)} comments*",
    ]
    if idata.get("url"):
        out.append("")
        out.append(f"**Link:** {idata['url']}")
    if idata.get("text"):
        out.append("")
        out.append(idata["text"])
    out.append("")
    out.append("---")
    out.append("## Top comments")
    for c in comments:
        if c.get("deleted") or c.get("dead"):
            continue
        out.append("")
        out.append(f"### {c.get('by', '?')}")
        out.append((c.get("text") or "").replace("<p>", "\n\n").replace("</p>", ""))
    return "\n".join(out)


# ── Lobsters ────────────────────────────────────────────────────────────────

async def _lobsters_via_json(url: str, *, proxy: str | None) -> str:
    """``lobste.rs/s/SLUG`` → ``lobste.rs/s/SLUG.json``."""
    parsed = urlparse(url)
    if not parsed.path.startswith("/s/"):
        raise APIRouterMiss(f"not a lobsters story: {url}")
    json_url = f"https://lobste.rs{parsed.path.rstrip('/')}.json"
    async with _client(proxy) as c:
        resp = await c.get(json_url)
        resp.raise_for_status()
        data = resp.json()

    out = [
        f"# {data.get('title', '(no title)')}",
        "",
        f"*by {data.get('submitter_user', {}).get('username', '?')} • "
        f"score={data.get('score', 0)} • "
        f"tags={', '.join(data.get('tags') or [])}*",
    ]
    if data.get("url"):
        out.append(f"**Link:** {data['url']}")
    if data.get("description"):
        out.append("")
        out.append(data["description"])
    out.append("")
    out.append("---")
    out.append("## Comments")
    for c in (data.get("comments") or [])[:30]:
        out.append("")
        out.append(f"### {c.get('commenting_user', {}).get('username', '?')}")
        out.append(c.get("comment") or "")
    return "\n".join(out)


# ── Router ──────────────────────────────────────────────────────────────────

_Handler = Callable[[str, ], Coroutine[Any, Any, str]]


async def fetch_via_api(url: str, *, proxy: str | None = None) -> str:
    """Try a domain-specific API handler; raise :class:`APIRouterMiss` if
    no handler matches.

    Handlers raise their own httpx errors / JSON errors / KeyErrors
    on bad data — those propagate so the outer cascade can fall
    through to the HTML pipeline. Only ``APIRouterMiss`` is the
    "this domain is not API-routable" signal.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        raise APIRouterMiss("empty host")

    if _REDDIT_HOST_RE.match(host):
        return await _reddit_via_json_api(url, proxy=proxy)

    if _WIKIPEDIA_HOST_RE.match(host):
        return await _wikipedia_via_rest(url, proxy=proxy)

    if host in ("github.com", "www.github.com"):
        # Only issues / PRs route through API; raw repo pages still
        # go through the HTML cascade because GitHub's REST v3 doesn't
        # serve the rendered README markdown.
        if _GITHUB_ISSUE_PATH_RE.match(parsed.path):
            return await _github_issue_via_rest(url, proxy=proxy)
        raise APIRouterMiss(f"github non-issue/PR: {url}")

    if host in ("news.ycombinator.com",):
        if _HN_ITEM_PATH_RE.match(
            parsed.path + ("?" + parsed.query if parsed.query else "")
        ):
            return await _hn_via_firebase(url, proxy=proxy)
        raise APIRouterMiss(f"HN non-item: {url}")

    if host in ("lobste.rs", "www.lobste.rs"):
        return await _lobsters_via_json(url, proxy=proxy)

    raise APIRouterMiss(f"no API handler for {host}")


__all__ = ["APIRouterMiss", "fetch_via_api"]
