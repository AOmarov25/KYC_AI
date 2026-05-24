"""Application settings via pydantic-settings."""

from __future__ import annotations

from functools import lru_cache
import json
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from kycai.access.policy import DMPolicy


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── App ──────────────────────────────────────────────────────────────
    app_env: Literal["development", "staging", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = False

    # ── API ──────────────────────────────────────────────────────────────
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    internal_startup_report_enabled: bool = False
    internal_startup_report_rate_limit_rpm: int = 30
    referral_enabled: bool = False

    # ── Telegram ─────────────────────────────────────────────────────────
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""  # without leading @ — used for deep-link URLs
    admin_telegram_ids: list[int] = Field(default_factory=list)
    allow_from_ids: list[int] = Field(default_factory=list)
    telegram_mode: Literal["polling", "webhook"] = "polling"
    telegram_webhook_url: str = ""
    telegram_webhook_path: str = "/telegram/webhook"
    telegram_webhook_secret: str = ""
    telegram_webhook_drop_pending_updates: bool = True
    telegram_webhook_allowed_updates: list[str] = Field(default_factory=list)
    # Bind address for the internal aiohttp server in webhook mode.
    # Cloudflare Tunnel → ZT IP 10.42.53.183:<listen_port> is the
    # canonical external ingress; the tunnel host delivers POSTs here.
    telegram_webhook_listen_host: str = "0.0.0.0"
    telegram_webhook_listen_port: int = 8081
    # Optional outbound proxy for Telegram Bot API (Mihomo / any HTTP/SOCKS5).
    # Empty string disables — bot talks to api.telegram.org directly.
    telegram_proxy_url: str = ""

    # Closed-test access-code flow (migration 0017_access_codes).
    # ``access_code_salt`` is mixed into the SHA-256 code hash so DB
    # dumps alone can't be rainbow-tabled. ``trial_days`` is the length
    # of the Enterprise trial granted on redemption. ``attempt_window``
    # + ``attempt_limit`` are the brute-force throttle (5 bad attempts
    # per 10 min by default).
    access_code_salt: str = "kycai-access-code-salt"
    trial_days: int = 3
    access_code_attempt_window_min: int = 10
    access_code_attempt_limit: int = 5

    # Shared secret for the ``/api/v1/admin/codes/new`` endpoint that
    # mints access codes over HTTP (so operators can generate codes
    # without opening the Telegram client). Empty = endpoint returns
    # 503 so a misconfigured deploy is fail-closed. Rotate this the
    # same way you rotate TELEGRAM_WEBHOOK_SECRET — the URL embeds it.
    admin_api_secret: str = ""

    @field_validator(
        "admin_telegram_ids",
        "allow_from_ids",
        mode="before",
    )
    @classmethod
    def parse_admin_ids(cls, v: object) -> list[int]:
        if isinstance(v, str):
            raw = v.strip()
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, list):
                    return [int(x) for x in parsed]
            return [int(x.strip()) for x in v.split(",") if x.strip()]
        return list(v) if v else []

    @field_validator("telegram_webhook_allowed_updates", mode="before")
    @classmethod
    def parse_allowed_updates(cls, v: object) -> list[str]:
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        return list(v) if v else []

    @property
    def admin_ids_set(self) -> set[int]:
        return set(self.admin_telegram_ids)

    @property
    def allow_from_set(self) -> set[int]:
        return set(self.allow_from_ids)

    # ── Telegram bot observability ─────────────────────────────────────
    telegram_metrics_enabled: bool = True
    telegram_metrics_host: str = "0.0.0.0"
    telegram_metrics_port: int = 9108

    # ── Telegram payments ───────────────────────────────────────────────
    telegram_provider_token: str = ""
    payments_usdt_enabled: bool = False
    payments_usdt_webhook_secret: str = ""
    payments_usdt_trc20_wallet: str = ""
    payments_usdt_erc20_wallet: str = ""
    payments_usdt_required_confirmations: int = 6
    payments_webhook_retry_max_attempts: int = 3
    # Multi-currency wallets (BTC/LTC/SOL/XRP/BNB) — same enable flag.
    payments_btc_wallet: str = ""
    payments_ltc_wallet: str = ""
    payments_sol_wallet: str = ""
    payments_xrp_wallet: str = ""
    payments_bnb_wallet: str = ""
    # Custom QR styling (qrcode lib).
    payments_qr_enabled: bool = True
    payments_qr_fill_color: str = "#000000"
    payments_qr_back_color: str = "#FFFFFF"
    # dv-merchant (dv.net) webhook adapter — uses SHA256(payload||secret),
    # X-Sign header. Operator generates secret in dv-merchant store-webhook UI
    # and pastes it here. Distinct from PAYMENTS_USDT_WEBHOOK_SECRET.
    payments_dvnet_webhook_secret: str = ""

    # ── DM policy ────────────────────────────────────────────────────────
    dm_policy: DMPolicy = DMPolicy.pairing
    dm_scope: Literal["per-channel-peer", "global"] = "per-channel-peer"
    pairing_pending_limit: int = 3
    pairing_code_ttl: int = 3600  # seconds

    # ── LLM (vLLM) ───────────────────────────────────────────────────────
    vllm_base_url: str = "http://localhost:8001/v1"
    vllm_api_key: str = "not-used"
    model_chat: str = "dphn/Dolphin-Mistral-24B-Venice-Edition"
    model_coder: str = "bknyaz/Qwen3-Coder-Next-REAM"

    # ── Database ─────────────────────────────────────────────────────────
    database_url: str = "postgresql+asyncpg://kycai:kycai@localhost:5432/kycai"

    # ── Redis ────────────────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Workspace ────────────────────────────────────────────────────────
    workspace_root: str = "/data/workspaces"

    # ── LLM behaviour ────────────────────────────────────────────────────
    stream_mode: bool = False  # set True to enable streaming Telegram replies
    self_reflector_enabled: bool = True
    multimodal_enabled: bool = True
    # Phase A — prompt revision flag. "v1" = legacy build_system_prompt
    # (no persona, no tone, untrusted-notes at bottom); "v2" = Track 4 §4
    # drafts (persona + untrusted-notes top + tone + vault rubric + refusals).
    # Default stays v1 until shadow eval promotes. Admin-only rollout first.
    prompt_revision: Literal["v1", "v2"] = "v1"
    # Phase A' — skills (Claude-Cowork-style domain packs). When enabled,
    # the SkillRegistry matches user messages against keyword triggers and
    # prepends matching skill bodies to the extra_system block. Default
    # off; admin-only canary first. See /opt/kyc/skills/ for packs.
    skills_enabled: bool = False
    skills_admin_only: bool = True
    skills_dir: str = "/opt/kyc/skills"
    skills_max_per_turn: int = 2
    skills_max_total_chars: int = 4000
    # Phase C.0 — sub-agent framework. Master flag registers the
    # `spawn_subagent` tool for the main agent_loop; canary flag keeps
    # access scoped to admin tids during validation. Flip via env only
    # after observing that the planner produces sensible plans on the
    # operator's own account. See docs/ops/post-activation-plan.md §6.
    subagents_enabled: bool = False
    subagents_admin_only: bool = True

    # ── Guided synthesis (structured-output reasoning lane) ────────────────
    # Phase F.3 — replace the reasoning-lane synthesis turn's free-form
    # text with a JSON-schema-validated SynthesisOutput (xgrammar-backed).
    # Outcome lines must cite a tool that actually succeeded this turn,
    # eliminating the «I deleted X» / «I saved Y» fabrication class on
    # the abliterated Qwen3.6-35B reasoning model. See
    # docs/plans/guided-synthesis.md for the full design and rollout.
    # Apply only on reasoning lane (coder/chat lanes are excluded).
    guided_synthesis_enabled: bool = False

    # ── Event-driven (Kafka) ───────────────────────────────────────────────
    kafka_enabled: bool = True
    kafka_bootstrap_servers: str = "kafka:9092"
    kafka_client_id: str = "kycai"
    kafka_topic_prefix: str = "kycai"

    # ── Tools ────────────────────────────────────────────────────────────
    tavily_api_key: str = ""

    # ── Tools: Phase 5.3 web-search quotas (per user, per day) ──────────
    # Phase E.18 — these are the FREE-tier / fallback caps; paid tiers
    # come from :mod:`kycai.config.plans.TOOLS_QUOTA_MATRIX`. Bumped
    # 20→50 / 30→75 because the L4 multi-step research flow can fire
    # 3-5 searches per user message — the prior values exhausted in
    # ~30 minutes of active testing.
    tools_quota_search_daily: int = 50
    tools_quota_fetch_daily: int = 75
    tools_quota_admin_daily: int = 200

    # ── Eval adapters (Phase 6A) ────────────────────────────────────────
    # Optional CoinGecko Demo-tier API key. With it, the crypto adapter
    # lifts from the anonymous ~10-30 req/min floor up to ~30 req/min
    # Demo, which keeps the eval's 10 back-to-back crypto cases out of
    # 429 territory. Without it the cases simply skip on rate-limit.
    coingecko_api_key: str = ""

    # ── Tools: Phase 5.3 web-search backends ────────────────────────────
    searxng_base_url: str = "http://kyc-searxng:8080"
    searxng_secret: str = ""
    jina_reader_base_url: str = "https://r.jina.ai"
    jina_api_key: str = ""
    # Phase 7A — self-hosted Crawl4AI + ReaderLM-v2 replace Jina Reader.
    crawl4ai_url: str = "http://10.200.0.2:11235"
    readerlm_url: str = "http://kyc-readerlm:8083"
    brave_search_api_key: str = ""
    search_provider_order: str = "searxng,brave,ddg,tavily"

    # Research-deep-overhaul Phase A — direct-API providers used by
    # /research. Independent of the agent-loop ``web_search`` chain
    # (which keeps using ``search_provider_order``). Toggle-only —
    # disabling all four falls back to ``web_search`` semantics.
    research_wikipedia_enabled: bool = True
    research_openalex_enabled: bool = True
    research_crossref_enabled: bool = True
    research_searxng_enabled: bool = True

    # Phase B — relevance / blacklist gates between provider output and
    # what reaches the user's source-preview bubble. Default-on; flip
    # off to fall back to Phase A behaviour for debugging.
    research_blacklist_enabled: bool = True
    research_entity_gate_enabled: bool = True
    research_relevance_rerank_enabled: bool = True

    # Phase C — claim-card pipeline. Default-OFF until soak. When off
    # the orchestrator uses the legacy single-shot synthesis path
    # (Phase F.7) — fully reversible without code changes.
    research_cards_enabled: bool = False

    # Phase D — adversarial audit pass on the synthesis output.
    # Default-OFF, depends on cards being enabled.
    research_skeptic_enabled: bool = False

    sandbox_enabled: bool = False
    sandbox_image: str = "python:3.14-slim"
    sandbox_cpu_limit: str = "0.5"
    sandbox_mem_limit: str = "128m"
    sandbox_timeout: int = 30
    sandbox_network_disabled: bool = True
    sandbox_read_only_rootfs: bool = True
    sandbox_pids_limit: int = 128
    sandbox_seccomp_profile: str = ""
    sandbox_apparmor_profile: str = "docker-default"

    # ── Voice ────────────────────────────────────────────────────────────
    voice_enabled: bool = False
    whisper_model: str = "base"
    tts_voice: str = "en-US-AriaNeural"

    # ── Rate limits ──────────────────────────────────────────────────────
    rate_rpm_free: int = 10
    rate_rpd_free: int = 5
    rate_tpd_free: int = 50_000
    rate_rpm_pro: int = 60
    rate_rpd_pro: int = 0
    rate_tpd_pro: int = 500_000

    # ── RAG ──────────────────────────────────────────────────────────────
    rag_top_k: int = 5
    rag_score_threshold: float = 0.7
    rag_embedder_provider: Literal["litellm", "hash"] = "litellm"
    rag_embedder_base_url: str = "http://litellm-proxy:4000/v1"
    rag_embedder_model: str = "kus-embed"
    rag_embedder_api_key: str = ""
    rag_embedder_timeout_s: float = 20.0
    rag_embedder_dims: int = 1024
    rag_embedder_allow_hash_fallback: bool = True

    # ── ZeroClaw orchestration ──────────────────────────────────────────
    zeroclaw_image: str = "ghcr.io/zeroclaw-labs/zeroclaw:latest"
    zeroclaw_network: str = "kus-internal"
    zeroclaw_mem_limit: str = "256m"
    zeroclaw_cpu_limit: float = 0.25
    zeroclaw_idle_timeout: int = 1800  # seconds (30 min)
    litellm_proxy_url: str = "http://litellm-proxy:4000/v1"
    litellm_master_key: str = ""

    # ── Nextcloud (Phase 12 per-user encrypted storage) ─────────────────
    # ``nextcloud_url`` is the base URL the bot uses to reach the
    # Nextcloud OCS + WebDAV endpoints — typically the kus-internal
    # hostname ``http://nextcloud``. ``admin_user`` / ``admin_password``
    # gate the OCS Provisioning API: every per-user account creation
    # and quota update authenticates as this admin. Empty strings mean
    # the cloud feature is disabled — handlers refuse with a clear
    # message instead of crashing.
    nextcloud_url: str = "http://nextcloud"
    nextcloud_admin_user: str = ""
    nextcloud_admin_password: str = ""
    nextcloud_default_quota_bytes: int = 2 * 1024 * 1024 * 1024   # 2 GiB
    remote_70b_enabled: bool = False
    remote_70b_api_base: str = "https://REMOTE_70B_PLACEHOLDER/v1"
    remote_70b_model: str = "hosted_vllm/REMOTE_70B_PLACEHOLDER"
    remote_70b_api_key: str = ""
    remote_70b_timeout_s: float = 35.0
    api_auth_mode: Literal["jwt", "static"] = "jwt"
    api_auth_token: str = ""
    api_jwt_secret: str = ""
    api_jwt_issuer: str = "kycai-api"
    api_jwt_audience: str = "kycai-clients"
    api_jwt_leeway_s: int = 30
    token_rotation_enabled: bool = True
    token_rotation_interval_s: int = 3600

    # ── Encryption ──────────────────────────────────────────────────────
    token_encryption_key: str = ""  # legacy single key support
    token_encryption_keys: list[str] = Field(default_factory=list)

    @field_validator("token_encryption_keys", mode="before")
    @classmethod
    def parse_token_keys(cls, v: object) -> list[str]:
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        return list(v) if v else []

    # ── Cloud integrations (Phase I1+) ────────────────────────────
    # Per-provider OAuth2 user-consent track for Drive / Dropbox /
    # OneDrive / Box / GitHub / Slack.  All gated behind a single
    # feature flag while OAuth apps are still being registered and
    # while only mock providers exist for testing.
    cloud_integrations_enabled: bool = False
    cloud_oauth_redirect_base_url: str = (
        "https://api.kycai.net/oauth/v1/callback"
    )
    # OAuth client credentials.  Empty values disable the
    # corresponding provider's `/connect` entry; the bot surfaces
    # a "not configured yet" hint rather than crashing.
    oauth_gdrive_client_id: str = ""
    oauth_gdrive_client_secret: str = ""
    oauth_dropbox_client_id: str = ""
    oauth_dropbox_client_secret: str = ""
    oauth_onedrive_client_id: str = ""
    oauth_onedrive_client_secret: str = ""
    oauth_box_client_id: str = ""
    oauth_box_client_secret: str = ""
    oauth_github_client_id: str = ""
    oauth_github_client_secret: str = ""
    oauth_slack_client_id: str = ""
    oauth_slack_client_secret: str = ""

    # ── Encrypted secret store ─────────────────────────────────────
    secret_store_dir: str = "/data/secrets"
    vault_enabled: bool = False
    vault_addr: str = "http://vault:8200"
    vault_token: str = ""
    vault_mount: str = "secret"
    vault_prefix: str = "kycai"
    vault_tls_verify: bool = True

    @property
    def token_keyring(self) -> list[bytes]:
        keys = [k.encode() for k in self.token_encryption_keys if k]
        if self.token_encryption_key:
            keys.insert(0, self.token_encryption_key.encode())
        return keys


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
