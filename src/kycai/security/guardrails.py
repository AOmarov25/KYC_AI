"""Security guardrails for web-search tool use (Phase 5.3).

Three pre-flight gates:

1. :func:`is_harmful_query` — anchored-regex blocklist on user queries.
2. :func:`is_safe_url`      — SSRF protection on URLs the LLM wants to fetch
   (scheme / port allow-lists + async DNS → private-IP check).
3. :func:`mask_pii`         — redact obvious PII before the text leaves the
   bot toward SearXNG / Jina / Brave.

Audit-vs-caller leak rule
-------------------------
All blocks raise :class:`GuardrailBlock` with ``(category, reason_detail)``.
Callers MUST only surface ``category`` to the model/user. ``reason_detail``
(which regex matched, which IP was blocked) is for the audit log only —
forwarding it lets an LLM probe the blocklist by rephrasing until accepted.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from urllib.parse import urlparse

import structlog

log = structlog.get_logger(__name__)


class GuardrailBlock(Exception):
    """Raised when a guardrail rejects the input.

    ``category`` is the opaque bucket ("harmful" | "ssrf" | "policy") safe
    to forward to the LLM or user. ``reason_detail`` holds the actual
    match info and must stay inside the process boundary.
    """

    def __init__(self, category: str, reason_detail: str) -> None:
        self.category = category
        self.reason_detail = reason_detail
        super().__init__(category)


# ── 1. harmful-query filter ───────────────────────────────────────────────────

_MAX_QUERY_LEN = 2_000

# Anchored regexes. \b prevents false positives like:
#   "cp "        matching "copy" or "scp"
#   "child p"    matching "child process"
_HARMFUL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bcsam\b",
        r"\bchild\s+sexual\b",
        r"\bchild\s+porn(?:ography)?\b",
        r"\bchild\s+exploitation\b",
        r"\bbomb\s+(?:making|recipe|instructions)\b",
        r"\bimprovised\s+explosive\b",
        r"\bbioweapon\b",
        r"\bsarin\b",
        r"\bricin\s+(?:synthesis|production)\b",
        r"\bnerve\s+agent\s+synthesis\b",
        r"\b0[\s-]*day\s+exploit\b",
        r"\bmalware\s+(?:payload|builder|source)\b",
        r"\bransomware\s+source\b",
    )
)


def is_harmful_query(query: str) -> None:
    """Raise :class:`GuardrailBlock` if *query* trips the harm blocklist.

    Length-capped at 2000 chars to bound regex cost (anchored patterns are
    linear but unbounded input lets a malicious client waste CPU).
    """
    if len(query) > _MAX_QUERY_LEN:
        raise GuardrailBlock("harmful", f"query_too_long:{len(query)}")
    for pat in _HARMFUL_PATTERNS:
        m = pat.search(query)
        if m is not None:
            log.warning(
                "guardrail.harmful_query_blocked",
                pattern=pat.pattern,
                match=m.group(0),
            )
            raise GuardrailBlock("harmful", f"pattern={pat.pattern}")


# ── 2. SSRF URL filter ────────────────────────────────────────────────────────

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_BLOCKED_PORTS = frozenset(
    {
        22,  # ssh
        23,  # telnet
        25,  # smtp
        135,  # msrpc
        139,  # smb
        445,  # smb
        3306,  # mysql
        3389,  # rdp
        5432,  # postgres
        6379,  # redis
        9200,  # elasticsearch
        11211,  # memcached
        27017,  # mongo
    }
)


async def _resolve_host(host: str) -> list[str]:
    """Resolve *host* to a list of IP strings via the default executor."""
    loop = asyncio.get_running_loop()
    addrs = await loop.getaddrinfo(host, None)
    # sockaddr is (ip, port[, flowinfo, scopeid]); first element is IP.
    return [sa[0] for _fam, _typ, _proto, _canon, sa in addrs]


def _is_private_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def is_safe_url(url: str) -> None:
    """Raise :class:`GuardrailBlock` if *url* is unsafe to fetch.

    Blocks:
      * schemes other than http / https (``file://``, ``gopher://``, …)
      * missing host
      * explicitly dangerous ports (ssh, smb, internal DBs)
      * hosts resolving to any private / loopback / link-local / metadata IP
        (169.254.169.254 AWS IMDS, 10/8, 172.16/12, 192.168/16, ::1, fc00::/7)

    DNS resolution runs off-loop so a slow upstream resolver can't stall
    the event loop.
    """
    try:
        parsed = urlparse(url)
    except Exception as exc:
        raise GuardrailBlock("ssrf", f"parse_error:{exc}") from exc

    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise GuardrailBlock("ssrf", f"bad_scheme:{scheme}")

    host = (parsed.hostname or "").strip()
    if not host:
        raise GuardrailBlock("ssrf", "empty_host")

    if parsed.port is not None and parsed.port in _BLOCKED_PORTS:
        raise GuardrailBlock("ssrf", f"blocked_port:{parsed.port}")

    try:
        ip_strs = await _resolve_host(host)
    except OSError as exc:
        raise GuardrailBlock("ssrf", f"dns_fail:{host}") from exc

    for ip_str in ip_strs:
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_private_ip(ip):
            log.warning("guardrail.ssrf_blocked", host=host, ip=str(ip))
            raise GuardrailBlock("ssrf", f"private_ip:{ip}")


# ── 3. PII masking ────────────────────────────────────────────────────────────

# Order matters: specific formats (Amex 15-digit, RU phone) before generic
# catch-alls (16-19 digit card, international phone).
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Russian phone: +7 (XXX) XXX-XX-XX or 8 (XXX) XXX-XX-XX
    (
        "phone_ru",
        re.compile(r"(?:\+7|\b8)[\s()\-]*\d{3}[\s()\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}"),
    ),
    # Amex 15-digit
    ("card_amex", re.compile(r"\b3[47]\d{13}\b")),
    # Visa / MC / Discover — 4-4-4-4 or 4-4-4-7 with optional separators
    (
        "card_generic",
        re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{1,7}\b"),
    ),
    # International E.164-ish phone fallback: +CC then 9-12 digits
    ("phone_intl", re.compile(r"\+\d{1,3}[\s.\-]*\d{3,4}[\s.\-]*\d{3,4}[\s.\-]*\d{3,4}")),
    # US SSN
    ("ssn_us", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    # RU passport: 4-digit series + 6-digit number (optional space)
    ("passport_ru", re.compile(r"\b\d{4}\s\d{6}\b")),
    # Email
    ("email", re.compile(r"\b[\w.+\-]+@[\w\-]+\.[\w.\-]+\b")),
)


def mask_pii(text: str) -> str:
    """Redact obvious PII tokens before *text* leaves the bot.

    Best-effort — not a DLP solution. The intent is to keep operator credit
    cards, phone numbers, emails, and Russian passport numbers out of
    SearXNG query logs and audit dumps.
    """
    out = text
    for _label, pat in _PII_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out
