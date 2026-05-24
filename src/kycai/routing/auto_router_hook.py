"""LiteLLM pre_call hook that auto-routes completions based on content + tier.

Four-level decision (Phase B.2):

  Level 1   explicit /code or /think command → forced category
  Level 1.5 rule-first fast-path (Phase B.2, <1 ms) from
            ``deployment/routing/rules.yaml`` — strict rules bypass the
            classifier entirely, soft rules are a preference the
            classifier can override
  Level 2   classifier call — bge-m3-zeroshot (default),
            kus-router / Arch-Router (opt-in via ROUTER_BACKEND), or
            hybrid (arch-router with bge-m3 fallback)
  Level 3   tier enforcement with descending-priority downgrade chain
            (code → reasoning → chat) — ALWAYS runs; rules never
            bypass tier enforcement

Final model name is written into ``data["model"]`` and the decision is
stored under ``data["metadata"]["auto_routing"]`` for observability.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
import yaml
from prometheus_client import Counter, Histogram

try:  # litellm is a runtime dep in proxy + tests, but keep import defensive
    from litellm.integrations.custom_logger import CustomLogger
except ImportError:  # pragma: no cover — only used when litellm absent
    class CustomLogger:  # type: ignore[no-redef]
        pass

logger = logging.getLogger(__name__)

# Phase E.23 — wire the ``kycai`` parent logger to stdout so INFO /
# WARNING / ERROR lines from kycai.* descendants (auto_router_hook,
# cloud_budget, model_registry, …) actually surface in
# ``docker logs kyc-litellm-proxy-1``. LiteLLM's stdout JSON formatter
# only attaches handlers to the loggers it ships with (``litellm.*``,
# ``LiteLLM.*``); third-party plugins inherit no handler by default.
# Without this fix the ``cloud_budget.blocked`` info line silently
# disappears, masking the budget gate when it fires (Phase E.21
# regression context). Idempotent — only attaches if no handler is
# present so reload doesn't double-emit.
_kycai_logger = logging.getLogger("kycai")
if not _kycai_logger.handlers:
    _h = logging.StreamHandler(sys.stdout)
    _h.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s %(name)s] %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%SZ",
        )
    )
    _kycai_logger.addHandler(_h)
    _kycai_logger.setLevel(logging.INFO)
    _kycai_logger.propagate = False


# LiteLLM's callback loader (``litellm.proxy.types_utils.utils.get_instance_fn``)
# imports this file with ``importlib.util.spec_from_file_location`` +
# ``spec.loader.exec_module``, which runs the module body *without*
# registering it under ``kycai.routing.auto_router_hook`` in ``sys.modules``.
# When downstream code then does ``from kycai.routing.model_registry
# import ...`` Python has to load ``kycai.routing`` — whose ``__init__``
# re-imports *this* module, triggers the module body a second time, and
# ``prometheus_client.Counter`` raises ``ValueError: Duplicated timeseries
# in CollectorRegistry``. The whole cloud-promotion path then silently
# falls through to local.
#
# Fix: register this module under its canonical package path *before* the
# Counter instances below run so the second load short-circuits to the
# already-loaded module instead of re-executing the body.
import sys as _sys
import types as _types


class _LiveNamespaceModule(_types.ModuleType):
    """ModuleType whose attribute lookup reads from a live ``globals()``
    dict instead of a snapshot.

    Background: LiteLLM's callback loader
    (``litellm.proxy.types_utils.utils.get_instance_fn``) uses
    ``importlib.util.spec_from_file_location`` + ``spec.loader.exec_module``
    which leaves the new module *out* of ``sys.modules`` during body
    execution. When later code imports ``kycai.routing.<sibling>``,
    Python falls back to loading ``kycai.routing`` from scratch, whose
    ``__init__.py`` re-imports *this* module and ``prometheus_client``
    then raises ``Duplicated timeseries in CollectorRegistry``.

    Publishing a live-namespace proxy into ``sys.modules`` short-circuits
    the re-load — the second loader finds the already-registered module
    and skips re-execution, while lookups like
    ``from kycai.routing.auto_router_hook import Counter`` still
    resolve against the original body's namespace.
    """

    def __init__(self, name: str, live_globals: dict):
        super().__init__(name)
        object.__setattr__(self, "_live_globals", live_globals)

    def __getattr__(self, name: str):
        live = object.__getattribute__(self, "_live_globals")
        try:
            return live[name]
        except KeyError:
            raise AttributeError(name)


_CANONICAL_MODULE_NAME = "kycai.routing.auto_router_hook"
if _CANONICAL_MODULE_NAME not in _sys.modules:
    _sys.modules[_CANONICAL_MODULE_NAME] = _LiveNamespaceModule(
        _CANONICAL_MODULE_NAME, globals()
    )


def _reuse_existing_metric(name):
    """Return the existing Prometheus collector registered under *name*.

    Used when ``Counter(...)``/``Histogram(...)`` raise
    ``Duplicated timeseries`` during a second module load — we reuse the
    already-registered collector rather than crash.
    """
    from prometheus_client import REGISTRY

    for collector in list(REGISTRY._collector_to_names):  # type: ignore[attr-defined]
        if getattr(collector, "_name", None) == name:
            return collector
    return None


# Stage-5 integration handles — imported here so ``async_pre_call_hook``
# doesn't re-import on every request (which would hit the sys.modules
# re-entrancy trap described above).
try:
    from kycai.config.plans import (
        _resolve_cloud_tier as _RESOLVE_CLOUD_TIER,
        cloud_enabled_for_plan as _CLOUD_ENABLED_FOR_PLAN,
        get_cloud_budget_caps as _GET_CLOUD_BUDGET_CAPS,
    )
    from kycai.llm.cloud_budget import (
        check_budget as _CHECK_BUDGET,
        record_block as _RECORD_BLOCK,
    )
    from kycai.routing.model_registry import (
        pick_cloud_aware_model as _PICK_CLOUD_AWARE_MODEL,
    )
except Exception:  # noqa: BLE001 — fail safe if any Stage-5 module missing
    _RESOLVE_CLOUD_TIER = None  # type: ignore[assignment]
    _CLOUD_ENABLED_FOR_PLAN = None  # type: ignore[assignment]
    _GET_CLOUD_BUDGET_CAPS = None  # type: ignore[assignment]
    _CHECK_BUDGET = None  # type: ignore[assignment]
    _RECORD_BLOCK = None  # type: ignore[assignment]
    _PICK_CLOUD_AWARE_MODEL = None  # type: ignore[assignment]

# Tier access matrix — aligned with Phase 7C brief (TIER_MATRIX).
TIER_MATRIX: dict[str, dict[str, Any]] = {
    "free": {
        "allowed": ["chat"],
        "default": "chat",
        "rpd": 10,
        "max_tokens": 512,
    },
    "chat_30": {
        "allowed": ["chat", "reasoning"],
        "default": "chat",
        "rpd": 100,
        "max_tokens": 2048,
    },
    "chat_50": {
        "allowed": ["chat", "reasoning", "code"],
        "default": "chat",
        "rpd": 500,
        "max_tokens": 4096,
    },
    "api_100": {
        "allowed": ["chat", "reasoning", "code", "embedding"],
        "default": "reasoning",
        "rpd": 3000,
        "max_tokens": 8192,
        "can_override": True,
    },
    # Phase E.12 — admin tier was missing here. _extract_tier() returns
    # "admin" (set by admin_sync via metadata.tier), but TIER_MATRIX.get
    # fell back to "free" (allowed=["chat"]), causing reasoning queries
    # from admins to downgrade via DOWNGRADE_CHAIN to chat. Phase B.3
    # cloud-promotion then saw category=chat where kus-chat (post-E.11.3
    # +30 local bonus) wins decisively over cloud chat aliases — net
    # result: 0 cloud routing for admins despite Phases E.6-E.11. Verified
    # via runtime diag log on 2026-04-26 03:05 UTC.
    #
    # Admin gets the same category surface as api_100 (all four), with
    # rpd=0 (unlimited — admin tier has no rate-limit cap on top of
    # virtual-key budget) and can_override=true.
    "admin": {
        "allowed": ["chat", "reasoning", "code", "embedding"],
        # Default is ``chat`` so the bge-m3 ML classifier's low-confidence
        # results (short greetings, ambiguous chitchat) land on the cheap
        # Alex2 GGUF tier instead of pulling reasoning out of Alex1 vLLM
        # for trivial messages. ML wins when confident; chat is the
        # fallback floor.
        "default": "chat",
        "rpd": 0,
        "max_tokens": 8192,
        "can_override": True,
    },
}

# Preserved kus-* naming from Session A Commit 12 deviation — LiteLLM aliases
# already pin to these; changing them would require re-binding every client.
CATEGORY_TO_ALIAS: dict[str, str] = {
    "chat": "kus-chat",
    "reasoning": "kus-reasoning",
    "code": "kus-coder",
    "embedding": "kus-embed",
}

# Downgrade order: most → least demanding. A category not allowed at a given
# tier falls through until we hit one that is. Final fallback = tier default.
DOWNGRADE_CHAIN: list[str] = ["code", "reasoning", "chat"]

def _counter(name, desc, labels):
    try:
        return Counter(name, desc, labels)
    except ValueError:
        existing = _reuse_existing_metric(name)
        if existing is not None:
            return existing
        raise


def _histogram(name, desc, labels=None, buckets=None):
    try:
        if labels is None and buckets is not None:
            return Histogram(name, desc, buckets=buckets)
        if labels is None:
            return Histogram(name, desc)
        if buckets is not None:
            return Histogram(name, desc, labels, buckets=buckets)
        return Histogram(name, desc, labels)
    except ValueError:
        existing = _reuse_existing_metric(name)
        if existing is not None:
            return existing
        raise


routing_decisions_total = _counter(
    "kycai_routing_decisions_total",
    "Total auto-routing decisions",
    ["tier", "classified", "final", "downgraded"],
)
routing_latency = _histogram(
    "kycai_routing_latency_seconds",
    "End-to-end auto-routing decision latency (incl. bge-m3 call)",
    buckets=[0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0],
)
router_service_failures = _counter(
    "kycai_router_service_failures_total",
    "Failures calling bge-m3 router service",
    ["error_type"],
)

# Phase 9C enrichment — three focused companion counters to the combined
# routing_decisions_total above. They are cheaper to query and alert on
# because each carries a single concern per label-set.
tier_downgrades_total = _counter(
    "kycai_router_tier_downgrades_total",
    "Count of routing decisions where the classified category was downgraded",
    ["tier", "from_category", "to_category"],
)
explicit_overrides_total = _counter(
    "kycai_router_explicit_overrides_total",
    "Count of explicit /code and /think commands that bypassed classification",
    ["command", "tier"],
)
category_distribution_total = _counter(
    "kycai_router_category_distribution_total",
    "Final category assignment distribution (post-tier-enforcement)",
    ["category"],
)

# Phase B.2 counters — rule fast-path hits, backend decisions, per-backend
# classifier latency. `pattern` labels use the rule's `description` to keep
# cardinality bounded (10-20 entries) instead of exploding on the regex
# source itself.
router_rule_hits_total = _counter(
    "kycai_router_rule_hits_total",
    "Rule fast-path matches by rule description",
    ["pattern", "strict"],
)
router_backend_decisions_total = _counter(
    "kycai_router_backend_decisions_total",
    "Which classifier backend produced a decision",
    ["backend", "category"],
)
router_classifier_latency_ms = _histogram(
    "kycai_router_classifier_latency_ms",
    "Per-backend classifier latency in ms (rule / bge-m3 / arch-router)",
    ["backend"],
    buckets=[1, 5, 10, 50, 100, 200, 500, 1000, 2000, 5000],
)


# ── Phase B.2 rule fast-path ────────────────────────────────────────────────

_VALID_CATEGORIES = frozenset(CATEGORY_TO_ALIAS.keys())
_DEFAULT_RULES_PATH = Path(
    os.environ.get("ROUTER_RULES_PATH", "/opt/kyc/deployment/routing/rules.yaml")
)


class Rule:
    """A single rule-first pattern loaded from rules.yaml.

    Intentionally NOT a dataclass — Python 3.13's dataclass inspector
    calls ``sys.modules.get(cls.__module__).__dict__`` when it sees
    Optional/subscripted fields, and ``cls.__module__`` comes back as
    ``None`` when LiteLLM loads this file via
    ``importlib.spec_from_file_location`` (its callback loader). Plain
    class with ``__slots__`` side-steps the issue and keeps the object
    immutable enough for our purposes.
    """

    __slots__ = (
        "pattern",
        "category",
        "strict",
        "description",
        "force_tool",
        "prefer_tool",
    )

    def __init__(
        self,
        *,
        pattern: str,
        category: str,
        strict: bool,
        description: str,
        force_tool: Optional[str] = None,
        prefer_tool: Optional[str] = None,
    ) -> None:
        self.pattern = pattern
        self.category = category
        self.strict = strict
        self.description = description
        self.force_tool = force_tool
        self.prefer_tool = prefer_tool

    def __repr__(self) -> str:
        return (
            f"Rule(description={self.description!r}, "
            f"category={self.category!r}, strict={self.strict})"
        )


class RuleHit:
    """Result of a successful rule match.

    Intentionally NOT a dataclass — Python 3.13's dataclass inspector
    trips on subscripted generics like ``re.Pattern[str]`` when the
    module is loaded via importlib.spec_from_file_location (as LiteLLM
    does for callbacks). Plain class side-steps the issue.
    """

    __slots__ = ("rule", "compiled")

    def __init__(self, rule: Rule, compiled: Any) -> None:
        self.rule = rule
        self.compiled = compiled

    def __repr__(self) -> str:
        return f"RuleHit(rule={self.rule.description!r})"


def load_rules(path: Optional[Path] = None) -> list[tuple[Rule, re.Pattern[str]]]:
    """Parse rules.yaml and return (rule, compiled_pattern) pairs.

    - Missing file → empty list with a warning log (fast-path disabled,
      everything falls through to the classifier).
    - Malformed YAML → empty list with an error log.
    - Invalid individual rule (unknown category, bad regex) → that rule
      is skipped with a warning; valid rules still load.
    """
    source = path or _DEFAULT_RULES_PATH
    if not source.exists():
        logger.warning(
            "rules.yaml not found at %s; rule fast-path disabled", source
        )
        return []
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        logger.error("rules.yaml parse error (%s): %s", source, exc)
        return []
    entries = raw.get("rules")
    if not isinstance(entries, list):
        logger.error("rules.yaml missing top-level `rules:` list at %s", source)
        return []

    loaded: list[tuple[Rule, re.Pattern[str]]] = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            logger.warning("rules.yaml entry %d is not a mapping; skipping", i)
            continue
        try:
            category = str(entry["category"])
            pattern_src = str(entry["pattern"])
            description = str(entry.get("description", f"rule_{i}"))
        except KeyError as missing:
            logger.warning(
                "rules.yaml entry %d missing required key %s; skipping",
                i,
                missing,
            )
            continue
        if category not in _VALID_CATEGORIES:
            logger.warning(
                "rules.yaml entry %r: unknown category %r; skipping",
                description,
                category,
            )
            continue
        try:
            compiled = re.compile(pattern_src, re.IGNORECASE)
        except re.error as exc:
            logger.warning(
                "rules.yaml entry %r: invalid regex %s; skipping",
                description,
                exc,
            )
            continue
        rule = Rule(
            pattern=pattern_src,
            category=category,
            strict=bool(entry.get("strict", False)),
            description=description,
            force_tool=entry.get("force_tool"),
            prefer_tool=entry.get("prefer_tool"),
        )
        loaded.append((rule, compiled))
    logger.info(
        "router rules loaded: %d valid from %s",
        len(loaded),
        source,
    )
    return loaded


def rule_match(
    query: str,
    rules: list[tuple[Rule, re.Pattern[str]]],
) -> Optional[RuleHit]:
    """Return the first matching rule, or None. O(n) in number of rules."""
    if not query:
        return None
    for rule, compiled in rules:
        if compiled.search(query):
            return RuleHit(rule=rule, compiled=compiled)
    return None


def enforce_tier(classified: str, tier: str) -> tuple[str, bool]:
    """Apply tier enforcement. Returns ``(final_category, was_downgraded)``.

    Unknown tiers collapse to the ``free`` rules (fail-closed).
    """
    tier_config = TIER_MATRIX.get(tier, TIER_MATRIX["free"])
    allowed = tier_config["allowed"]

    if classified in allowed:
        return classified, False

    try:
        start_idx = DOWNGRADE_CHAIN.index(classified)
    except ValueError:
        start_idx = 0

    for candidate in DOWNGRADE_CHAIN[start_idx:]:
        if candidate in allowed:
            return candidate, True

    return tier_config["default"], True


# LiteLLM user_role values that should bypass tier enforcement (they call
# the proxy for admin / eval / ops purposes — the virtual-key tenancy tiers
# don't apply). Treated as api_100 so every category is allowed.
_ADMIN_ROLES: frozenset[str] = frozenset({"proxy_admin", "proxy_admin_viewer"})


def _extract_tier(user_api_key_dict: Any) -> str:
    """Pull the ``tier`` label off the virtual-key metadata.

    Priority:
      1. Explicit ``metadata["tier"]`` on the virtual key
      2. Admin-role master-key calls (user_role ∈ _ADMIN_ROLES) → ``api_100``
      3. Default ``free``
    """
    if user_api_key_dict is None:
        return "free"
    metadata = getattr(user_api_key_dict, "metadata", None)
    if metadata and isinstance(metadata, dict):
        tier = metadata.get("tier")
        if tier:
            return tier
    user_role = getattr(user_api_key_dict, "user_role", None)
    if user_role in _ADMIN_ROLES:
        return "api_100"
    return "free"


_ARCH_ALIAS_TO_CATEGORY: dict[str, str] = {
    alias: category for category, alias in CATEGORY_TO_ALIAS.items()
}


def _parse_arch_router_category(raw: str) -> Optional[str]:
    """Extract a valid category from Arch-Router's (typically short) output.

    Accepts either a bare category word (``chat``/``reasoning``/``code``)
    or a ``kus-*`` alias. Tolerates surrounding punctuation / whitespace.
    Returns ``None`` if no known token appears — the caller treats that
    as a classifier miss and falls back.
    """
    if not raw:
        return None
    lowered = raw.lower()
    # Bare category word wins first (it's what the prompt asks for).
    for category in _VALID_CATEGORIES:
        if re.search(rf"\b{re.escape(category)}\b", lowered):
            return category
    # kus-* alias fallback (Arch-Router sometimes echoes the alias).
    for alias, category in _ARCH_ALIAS_TO_CATEGORY.items():
        if re.search(rf"\b{re.escape(alias)}\b", lowered):
            return category
    return None


def _last_user_text(messages: list[Any]) -> str:
    """Pull the last user message's text (string or list-of-parts)."""
    for msg in reversed(messages or []):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    return part.get("text", "")
    return ""


class AutoRouterHook(CustomLogger):
    """Intercepts chat completions and rewrites ``model`` based on content+tier."""

    def __init__(self) -> None:
        super().__init__()
        self.router_url = os.environ.get("ROUTER_URL", "http://10.200.0.2:8085")
        self.confidence_threshold = float(
            os.environ.get("ROUTER_CONFIDENCE_THRESHOLD", "0.5")
        )
        self.timeout = float(os.environ.get("ROUTER_TIMEOUT_SECONDS", "2.0"))
        self._client: Optional[httpx.AsyncClient] = None
        # Phase B.2 — rule fast-path + optional arch-router classifier.
        self._rules: list[tuple[Rule, re.Pattern[str]]] = load_rules()
        # ROUTER_BACKEND selects the classifier: "bge-m3" (default),
        # "arch-router", or "hybrid" (arch-router with bge-m3 fallback).
        self._router_backend = os.environ.get("ROUTER_BACKEND", "bge-m3").strip().lower()
        # Admin-canary env: comma-separated telegram_ids that opt into
        # non-default backends even when the process-level default is
        # still bge-m3.
        #
        # Single source of truth: prefer the canonical
        # ``ADMIN_TELEGRAM_IDS`` (same env var the bot reads via
        # ``Settings.admin_telegram_ids``). ``ROUTER_ADMIN_TIDS`` stays
        # accepted as an *override* for finer-grained rollouts (subset
        # of admins for a canary), but if it is empty/unset we fall
        # back to the bot's global admin list — eliminating the
        # dual-list drift that was caught during Phase 2 implementation
        # (see logs/hybrid-routing-investigation.md).
        _admin_env_router = os.environ.get("ROUTER_ADMIN_TIDS", "").strip()
        _admin_env = (
            _admin_env_router
            if _admin_env_router
            else os.environ.get("ADMIN_TELEGRAM_IDS", "")
        )
        self._admin_tids: frozenset[int] = frozenset(
            int(t.strip())
            for t in _admin_env.replace("[", "").replace("]", "").split(",")
            if t.strip().lstrip("-").isdigit()
        )
        self._admin_backend = os.environ.get(
            "ROUTER_ADMIN_BACKEND", "hybrid"
        ).strip().lower()
        # Phase 2 hybrid escalation — bge-m3-first, escalate to
        # arch-router only when bge-m3 confidence < this threshold.
        # Default 0.8 (industry standard 2026 — BAAI bge-m3 docs,
        # Nova OS production cascade, semantic-caching benchmarks).
        # BGE similarity scores cluster above 0.6, so 0.5 escalates
        # nothing; 0.7 was Phase B.2 conservative ramp-up; 0.8 is
        # the validated production default — see BAAI guidance and
        # the Tier 5 review prep notes (project_stage5_marathon).
        self._escalate_threshold = float(
            os.environ.get("ROUTER_ESCALATE_THRESHOLD", "0.8")
        )
        self._arch_router_model = os.environ.get(
            "ROUTER_ARCH_MODEL", "kus-router"
        )
        self._arch_router_base = os.environ.get(
            "ROUTER_ARCH_BASE", "http://vllm-router:8009/v1"
        )
        self._arch_router_timeout = float(
            os.environ.get("ROUTER_ARCH_TIMEOUT_SECONDS", "5.0")
        )
        # Phase B.3 — cloud-aware model selection. When enabled AND
        # the caller is an admin tid (ROUTER_ADMIN_TIDS), the scorer
        # picks from the full MODEL_REGISTRY (local + cloud) instead
        # of just the category-default local alias. Otherwise this
        # path is bypassed and Phase 7C/B.2 routing runs unchanged.
        self._cloud_routing_enabled = (
            os.environ.get("CLOUD_ROUTING_ENABLED", "false").strip().lower()
            == "true"
        )
        # 2026-04-27 — explicit posture log so the operator sees the
        # current state on every restart. Cloud routing was intentionally
        # left off in Phase G (operator decision: "не включать"). The
        # entire scoring framework (Phase E.10–E.23) is dormant code
        # behind this flag. If it ever flips to true, this WARNING line
        # is the smoking gun in production logs and the audit trail.
        if self._cloud_routing_enabled:
            logger.warning(
                "CLOUD_ROUTING_ENABLED=true detected — auto-router will "
                "promote queries to cloud LLMs (paid). Verify this is "
                "intentional. Phase G (2026-04-26) explicitly left this "
                "off; if it's now on, an operator made a deliberate "
                "decision and budget caps should be in place."
            )
        else:
            logger.info(
                "cloud_routing.posture=off (intentional, Phase G decision); "
                "scoring framework dormant; only explicit kus-* aliases route"
            )
        logger.info(
            "AutoRouterHook initialized: backend=%s (admin_backend=%s for %d tid(s)) "
            "bge-m3=%s threshold=%.2f arch=%s rules=%d",
            self._router_backend,
            self._admin_backend,
            len(self._admin_tids),
            self.router_url,
            self.confidence_threshold,
            self._arch_router_base,
            len(self._rules),
        )

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def _classify(self, query: str) -> tuple[Optional[str], float]:
        """Call the bge-m3 service. Returns ``(None, 0.0)`` on any failure."""
        bge_start = time.monotonic()
        try:
            client = await self._get_client()
            response = await client.post(
                f"{self.router_url}/route",
                json={"query": query[:2000]},
            )
            response.raise_for_status()
            data = response.json()
            router_classifier_latency_ms.labels(backend="bge-m3").observe(
                (time.monotonic() - bge_start) * 1000
            )
            return data["category"], float(data["confidence"])
        except httpx.TimeoutException:
            router_service_failures.labels(error_type="timeout").inc()
            logger.warning("Router service timeout")
            return None, 0.0
        except httpx.HTTPError as e:
            router_service_failures.labels(error_type="http_error").inc()
            logger.warning("Router service HTTP error: %s", e)
            return None, 0.0
        except Exception:
            router_service_failures.labels(error_type="unknown").inc()
            logger.exception("Router service unexpected error")
            return None, 0.0

    async def _arch_router_classify(
        self, query: str
    ) -> tuple[Optional[str], float]:
        """Call kus-router for classification. Returns ``(category, 1.0)`` on
        success, ``(None, 0.0)`` on failure or un-parseable output.

        Arch-Router-1.5B is a preference-aligned routing model; given a
        classification prompt it emits a short answer naming the target
        category. We parse the first kus-* alias or bare category word
        from the output. On malformed output we return ``None`` so the
        caller falls back to bge-m3 (hybrid mode) or the tier default.
        """
        arch_start = time.monotonic()
        system_prompt = (
            "Classify the user's request into exactly one of these categories: "
            "chat, reasoning, code. "
            "chat = small talk, greetings, translation, simple Q&A. "
            "reasoning = analysis, math, multi-step thinking, vault search. "
            "code = write / debug / refactor / explain program code. "
            "Reply with ONLY the single category word."
        )
        try:
            client = await self._get_client()
            response = await client.post(
                f"{self._arch_router_base.rstrip('/')}/chat/completions",
                json={
                    "model": self._arch_router_model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": query[:2000]},
                    ],
                    "max_tokens": 10,
                    "temperature": 0,
                },
                timeout=self._arch_router_timeout,
            )
            response.raise_for_status()
            body = response.json()
            raw = (
                body.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
                .lower()
            )
            router_classifier_latency_ms.labels(backend="arch-router").observe(
                (time.monotonic() - arch_start) * 1000
            )
            category = _parse_arch_router_category(raw)
            if category is None:
                logger.warning(
                    "arch-router returned un-parseable output: %r", raw[:80]
                )
                router_service_failures.labels(
                    error_type="arch_parse_failed"
                ).inc()
                return None, 0.0
            return category, 1.0
        except httpx.TimeoutException:
            router_service_failures.labels(error_type="arch_timeout").inc()
            logger.warning("arch-router timeout")
            return None, 0.0
        except httpx.HTTPError as exc:
            router_service_failures.labels(error_type="arch_http_error").inc()
            logger.warning("arch-router HTTP error: %s", exc)
            return None, 0.0
        except Exception:
            router_service_failures.labels(error_type="arch_unknown").inc()
            logger.exception("arch-router unexpected error")
            return None, 0.0

    def _pick_backend(self, user_api_key_dict: Any) -> str:
        """Choose the classifier backend for this caller.

        Respects the admin-canary env: a caller whose virtual key
        metadata carries a ``telegram_id`` in ``ROUTER_ADMIN_TIDS`` uses
        ``ROUTER_ADMIN_BACKEND`` (default ``hybrid``). Everyone else
        uses the process-level ``ROUTER_BACKEND`` (default ``bge-m3``).
        """
        if not self._admin_tids:
            return self._router_backend
        metadata = getattr(user_api_key_dict, "metadata", None) or {}
        tid_raw = metadata.get("telegram_id") if isinstance(metadata, dict) else None
        try:
            tid = int(tid_raw) if tid_raw is not None else None
        except (TypeError, ValueError):
            tid = None
        if tid is not None and tid in self._admin_tids:
            return self._admin_backend
        return self._router_backend

    async def _classify_with_backend(
        self, query: str, backend: str
    ) -> tuple[Optional[str], float, str]:
        """Dispatch to the chosen backend. Returns ``(category, confidence,
        effective_backend)`` — the third element reflects the actual
        backend that produced the answer (may differ from `backend` in
        hybrid mode after a fallback).

        Backends:

        * ``arch-router`` — Arch-Router-1.5B only.
        * ``hybrid`` — Arch-Router-first, falls back to bge-m3 only
          when Arch-Router *fails* (network / parse error). Dormant in
          production; kept for backwards-compat.
        * ``bge-m3-escalate`` — Phase 2: bge-m3 first (cheap +
          fast); if confidence is below ``ROUTER_ESCALATE_THRESHOLD``
          *or* bge-m3 returned no answer at all, escalate to
          Arch-Router. If Arch-Router agrees the call is cheap insurance;
          if it disagrees, the larger model wins (ambiguous queries are
          where Arch-Router is most useful). If Arch-Router itself
          fails, keep the bge-m3 answer (best-effort).
        * ``bge-m3`` (default) — bge-m3 only.
        """
        if backend == "arch-router":
            category, conf = await self._arch_router_classify(query)
            return category, conf, "arch-router"
        if backend == "hybrid":
            category, conf = await self._arch_router_classify(query)
            if category is not None:
                return category, conf, "arch-router"
            logger.info("hybrid: arch-router miss → falling back to bge-m3")
            category, conf = await self._classify(query)
            return category, conf, "bge-m3-fallback"
        if backend == "bge-m3-escalate":
            bge_category, bge_conf = await self._classify(query)
            if bge_category is not None and bge_conf >= self._escalate_threshold:
                # Bge-m3 is confident — no escalation needed.
                return bge_category, bge_conf, "bge-m3-escalate-direct"
            # Confidence is low (or bge-m3 missed entirely). Escalate.
            arch_category, arch_conf = await self._arch_router_classify(query)
            if arch_category is None:
                # Arch-Router also miss → fall back to whatever bge-m3
                # produced (None is also OK; the caller will use the
                # tier default).
                return bge_category, bge_conf, "bge-m3-low-conf-no-arch"
            if bge_category is not None and arch_category == bge_category:
                logger.info(
                    "bge-m3-escalate: agreement on %s (bge_conf=%.2f)",
                    arch_category,
                    bge_conf,
                )
                # Promote confidence to Arch-Router's 1.0 since both
                # classifiers agree — this lifts borderline queries
                # above the downstream confidence_threshold check.
                return arch_category, arch_conf, "arch-router-escalation-agree"
            logger.info(
                "bge-m3-escalate: disagreement bge=%s (%.2f) vs arch=%s — "
                "arch wins",
                bge_category,
                bge_conf,
                arch_category,
            )
            return arch_category, arch_conf, "arch-router-escalation-override"
        # default / "bge-m3"
        category, conf = await self._classify(query)
        return category, conf, "bge-m3"

    async def async_pre_call_hook(
        self,
        user_api_key_dict: Any,
        cache: Any,
        data: dict[str, Any],
        call_type: Literal[
            "completion",
            "text_completion",
            "embeddings",
            "image_generation",
            "moderation",
            "audio_transcription",
        ],
    ) -> Optional[dict[str, Any]]:
        start = time.time()

        # Only rewrite chat / text completions. LiteLLM uses the "a"-prefixed
        # variants for the async code path, so accept both. Embeddings,
        # moderation, image-gen, etc. pass through untouched.
        if call_type not in ("completion", "acompletion", "text_completion", "atext_completion"):
            return data

        tier = _extract_tier(user_api_key_dict)
        tier_config = TIER_MATRIX.get(tier, TIER_MATRIX["free"])

        # Admin / master-key calls with an already-valid kus-* alias: respect
        # the explicit choice. The eval harness and ops scripts pin the model
        # via agent_loop's `role` kwarg and shouldn't be re-classified by the
        # router. Non-kus-* aliases still flow through normal routing.
        user_role = getattr(user_api_key_dict, "user_role", None)
        if user_role in _ADMIN_ROLES:
            explicit_model = data.get("model", "")
            if explicit_model in set(CATEGORY_TO_ALIAS.values()):
                logger.debug("Admin explicit model respected: %s", explicit_model)
                return data

        # Phase E.19 — paid-tier explicit kus-* alias bypass. Mirrors the
        # admin-role rule above so coder_loop / handle_streaming / any
        # other code path that PINS a concrete local alias stays pinned
        # for ALL users whose tier allows that category. Pre-E.19 only
        # admin master-key calls were honoured, which silently broke
        # ``/code`` for paid Telegram users — the bot strips the
        # ``/code`` prefix before sending, so the Level-1 explicit-command
        # detector below never matched, and the cloud-promotion path
        # then routed reasoning-shaped code tasks to or-gpt5.
        explicit_model = data.get("model", "")
        if explicit_model in set(CATEGORY_TO_ALIAS.values()):
            for category, alias in CATEGORY_TO_ALIAS.items():
                if explicit_model == alias and category in tier_config["allowed"]:
                    logger.info(
                        "Auto-route bypassed (explicit kus-* alias respected): "
                        "model=%s tier=%s",
                        explicit_model,
                        tier,
                    )
                    return data
            # Tier doesn't allow this category — fall through to auto-routing
            # so the downgrade chain picks an allowed alternative.

        # api_100 X-Auto-Route header escape hatch (legacy). Now subsumed
        # by the unconditional kus-* bypass above for kus-* aliases, but
        # preserved for non-kus-* future aliases that may still want
        # opt-out semantics gated by the explicit metadata flag.
        if tier_config.get("can_override") and (
            data.get("metadata", {}).get("x-auto-route") == "false"
        ):
            for category, alias in CATEGORY_TO_ALIAS.items():
                if explicit_model == alias and category in tier_config["allowed"]:
                    logger.info(
                        "Auto-route bypassed for api_100 user: model=%s", explicit_model
                    )
                    return data
            # Invalid explicit choice → fall through to auto-routing.

        last_user_msg = _last_user_text(data.get("messages", []))
        if not last_user_msg:
            return data

        query_stripped = last_user_msg.strip()
        classified_category: Optional[str] = None
        confidence = 1.0
        explicit_command = False
        # Phase B.2 — rule fast-path bookkeeping.
        rule_hit: Optional[RuleHit] = None
        rule_backend_label = "rule-miss"
        effective_backend = "none"
        force_tool_hint: Optional[str] = None
        prefer_tool_hint: Optional[str] = None

        # Level 1: explicit commands
        if query_stripped.startswith("/code"):
            classified_category = "code"
            explicit_command = True
        elif query_stripped.startswith("/think"):
            classified_category = "reasoning"
            explicit_command = True

        # Level 1.5: rule fast-path. Strict hits bypass the classifier
        # entirely; soft hits are a preference that the classifier can
        # still override. Rules never bypass tier enforcement (that
        # runs at Level 3 below on whatever category is set here).
        if classified_category is None and self._rules:
            rule_start = time.monotonic()
            rule_hit = rule_match(query_stripped, self._rules)
            router_classifier_latency_ms.labels(backend="rule").observe(
                (time.monotonic() - rule_start) * 1000
            )
            if rule_hit is not None:
                router_rule_hits_total.labels(
                    pattern=rule_hit.rule.description,
                    strict=str(rule_hit.rule.strict).lower(),
                ).inc()
                force_tool_hint = rule_hit.rule.force_tool
                prefer_tool_hint = rule_hit.rule.prefer_tool
                if rule_hit.rule.strict:
                    classified_category = rule_hit.rule.category
                    rule_backend_label = "rule-strict"
                    effective_backend = "rule-strict"

        # Level 2: classifier (bge-m3, arch-router, or hybrid). Picked
        # per-caller via _pick_backend so admin tids can canary without
        # flipping the global default. Soft rule hits set a preference
        # the classifier result may or may not match.
        if classified_category is None:
            backend_choice = self._pick_backend(user_api_key_dict)
            category, conf, effective_backend = await self._classify_with_backend(
                last_user_msg, backend_choice
            )
            if category is not None and conf >= self.confidence_threshold:
                classified_category = category
                confidence = conf
            else:
                classified_category = tier_config["default"]
                confidence = conf

            # Soft rule override logging — informational only. If the
            # soft rule's category and classifier agree, great. If
            # not, the classifier wins (we trust it on ambiguous
            # phrasing).
            if rule_hit is not None and not rule_hit.rule.strict:
                if classified_category != rule_hit.rule.category:
                    logger.info(
                        "soft rule %r (%s) overridden by %s → %s",
                        rule_hit.rule.description,
                        rule_hit.rule.category,
                        effective_backend,
                        classified_category,
                    )
                    rule_backend_label = f"{effective_backend}-over-soft-rule"
                else:
                    rule_backend_label = f"{effective_backend}-agrees-soft-rule"

        router_backend_decisions_total.labels(
            backend=effective_backend or rule_backend_label,
            category=classified_category,
        ).inc()

        # Level 3: tier enforcement
        final_category, was_downgraded = enforce_tier(classified_category, tier)
        final_alias = CATEGORY_TO_ALIAS.get(final_category, CATEGORY_TO_ALIAS["chat"])

        # Phase B.3 — cloud-aware model promotion. Gated two ways:
        #   1) master flag CLOUD_ROUTING_ENABLED=true
        #   2) tier's TIER_CLOUD_MATRIX row has cloud_enabled=true
        # Plus a soft gate: the call must carry a known telegram_id
        # because per-user cloud budget tracking is keyed on tid. This
        # silently skips cloud promotion for master-key / proxy_admin
        # role calls (eval harnesses, curl probes) which have no
        # telegram_id metadata.
        #
        # Phase E.17 (2026-04-26) — REMOVED ``is_admin_canary``
        # restriction that limited cloud promotion to telegram_ids in
        # ROUTER_ADMIN_TIDS. That gate was a Stage 5 canary rollout
        # leftover that was kept after the Phase E.10 re-enable. Result:
        # paid plans (chat_30 / chat_50 / api_100 / admin) all silently
        # routed local because ``TIER_CLOUD_MATRIX[tier].cloud_enabled``
        # was checked AFTER the canary tid filter. Now the canonical
        # gate is per-tier ``cloud_enabled``, matching the documented
        # product invariant: paid users get cloud, free does not.
        cloud_chosen: Optional[str] = None
        if self._cloud_routing_enabled:
            metadata_dict = getattr(user_api_key_dict, "metadata", None) or {}
            tid_raw = (
                metadata_dict.get("telegram_id")
                if isinstance(metadata_dict, dict)
                else None
            )
            try:
                caller_tid = int(tid_raw) if tid_raw is not None else None
            except (TypeError, ValueError):
                caller_tid = None
            if (
                caller_tid is not None
                and _CLOUD_ENABLED_FOR_PLAN is not None
                and _PICK_CLOUD_AWARE_MODEL is not None
                and _CLOUD_ENABLED_FOR_PLAN(tier)
            ):
                # Translate the rate-limit tier ("api_100" etc.) into
                # the plan-ladder tier the registry scorer expects
                # ("enterprise" etc.). Without this, ``tier_allows``
                # inside ``pick_cloud_aware_model`` rejects every paid
                # cloud profile and the scorer silently returns the
                # local fallback.
                cloud_tier = (
                    _RESOLVE_CLOUD_TIER(tier) if _RESOLVE_CLOUD_TIER else tier
                )
                daily_cap, monthly_cap = _GET_CLOUD_BUDGET_CAPS(tier)

                # Stage 5.0 pre-call budget gate. Reads live
                # user_cloud_budget so a user who exhausted today's
                # allowance falls back to local alias silently — the
                # inference still completes, it just stays off the
                # cloud-tier for the rest of the day. Fails closed on
                # any DB error (safer than fail-open for $).
                decision = None
                if _CHECK_BUDGET is not None:
                    # Phase E.8 race-window guard: reserve a small
                    # estimate so two concurrent calls on a tight cap
                    # can't both pass the gate before either writes
                    # back.
                    #
                    # Phase E.21 — race reservation is now PROPORTIONAL
                    # to the daily cap (5%, capped to $0.05 absolute).
                    # The prior fixed $0.10 reservation ate 10% of the
                    # admin / enterprise $1/day budget, which silently
                    # blocked every cloud call once a user had spent
                    # >$0.90 (verified empirically: tid 44823716 hit
                    # this gate from 04:08 UTC until day-roll, every
                    # admin-reasoning call falling back to local).
                    # Cap is 5% so it scales gracefully across pro
                    # ($0.20/day → $0.01 reservation), enterprise
                    # ($1/day → $0.05), and any future higher tier.
                    # Absolute floor / ceiling kept at $0.05 because
                    # a cheap T1 cloud call estimates around $0.005-0.01
                    # input + a small completion — $0.05 covers a
                    # full 30K-input / 4K-output mid-tier turn.
                    _race_reservation = min(0.05, max(0.005, daily_cap * 0.05))
                    try:
                        decision = await _CHECK_BUDGET(
                            caller_tid=caller_tid,
                            daily_cap_usd=daily_cap,
                            monthly_cap_usd=monthly_cap,
                            estimated_cost_usd=_race_reservation,
                        )
                    except Exception:  # noqa: BLE001 — safety net
                        decision = None

                if decision is not None and not decision.allowed:
                    if _RECORD_BLOCK is not None:
                        _RECORD_BLOCK(reason=decision.reason, tier=tier)
                    logger.info(
                        "cloud_budget.blocked tier=%s reason=%s caller_tid=%s",
                        tier,
                        decision.reason,
                        caller_tid,
                    )
                else:
                    effective_budget = (
                        decision.remaining_usd if decision is not None else daily_cap
                    )
                    chosen = _PICK_CLOUD_AWARE_MODEL(
                        category=final_category,
                        user_tier=cloud_tier,
                        budget_remaining_usd=effective_budget,
                    )
                    if chosen is not None:
                        cloud_chosen = chosen.alias
                        final_alias = chosen.alias
                        logger.info(
                            "cloud-aware scorer picked %s (category=%s tier=%s budget=$%.4f)",
                            chosen.alias,
                            final_category,
                            tier,
                            effective_budget,
                        )

        latency = time.time() - start
        routing_latency.observe(latency)
        routing_decisions_total.labels(
            tier=tier,
            classified=classified_category,
            final=final_category,
            downgraded=str(was_downgraded).lower(),
        ).inc()

        # Phase 9C companion counters — focused views on the same decision
        # so dashboards/alerts don't have to slice the combined counter.
        category_distribution_total.labels(category=final_category).inc()
        if explicit_command:
            # `/code` and `/think` are the only two commands that set this
            # branch; classified_category holds the resolved command name.
            explicit_overrides_total.labels(
                command=classified_category, tier=tier
            ).inc()
        if was_downgraded:
            tier_downgrades_total.labels(
                tier=tier,
                from_category=classified_category,
                to_category=final_category,
            ).inc()

        original_model = data.get("model", "unknown")
        data["model"] = final_alias

        # Auto-enable thinking when classifier (not explicit command) picks
        # reasoning. Explicit /think already hits reasoning with thinking on
        # via the existing kus-reasoning alias defaults.
        if final_category == "reasoning" and not explicit_command:
            extra_body = data.setdefault("extra_body", {})
            chat_template_kwargs = extra_body.setdefault("chat_template_kwargs", {})
            chat_template_kwargs.setdefault("enable_thinking", True)

        metadata = data.setdefault("metadata", {})
        metadata["auto_routing"] = {
            "original_model": original_model,
            "classified": classified_category,
            "final_category": final_category,
            "final_alias": final_alias,
            "confidence": round(confidence, 3),
            "tier": tier,
            "downgraded": was_downgraded,
            "explicit_command": explicit_command,
            "latency_ms": round(latency * 1000, 2),
            # Phase B.2 fields. effective_backend is "rule-strict",
            # "bge-m3", "arch-router", "bge-m3-fallback", or "none" (for
            # explicit commands that never reached the classifier).
            "effective_backend": effective_backend,
            "rule_description": rule_hit.rule.description if rule_hit else None,
            "rule_strict": rule_hit.rule.strict if rule_hit else None,
            "force_tool": force_tool_hint,
            "prefer_tool": prefer_tool_hint,
            # Phase B.3 — cloud-aware scorer decision. None means either
            # the gate (flag/admin/tier) didn't fire OR the scorer
            # returned nothing better than the local default.
            "cloud_chosen": cloud_chosen,
        }

        logger.debug(
            "Routed: tier=%s original=%s classified=%s final=%s downgraded=%s conf=%.2f",
            tier,
            original_model,
            classified_category,
            final_alias,
            was_downgraded,
            confidence,
        )

        return data


# Module-level instance for LiteLLM config. LiteLLM resolves callback strings
# of the form "kycai.routing.auto_router_hook.proxy_handler_instance".
proxy_handler_instance = AutoRouterHook()
