"""Provider-agnostic abstraction for cloud / collab integrations.

The contract is intentionally narrow.  Storage providers (Drive, Dropbox,
OneDrive, Box) implement everything; collab providers (GitHub, Slack) use
specialized LLM tools and raise ``NotImplementedError`` on the generic
storage methods that don't map cleanly to their domain.

The abstraction is a runtime-checkable ``Protocol`` rather than an ABC
so test fakes can satisfy it structurally without inheriting.  Concrete
providers SHOULD still subclass it for IDE help and ``__init_subclass__``
hooks (auto-registration in I3+).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar, Literal, Protocol, runtime_checkable


ProviderKind = Literal["storage", "collab"]


# ----------------------------- exceptions ----------------------------------


class IntegrationError(Exception):
    """Base for all integration-layer failures."""


class IntegrationUnavailable(IntegrationError):
    """Provider unreachable, credentials missing, or scope insufficient.

    Distinct from per-call 4xx errors — signals that the connection
    itself is unusable and should be flagged ``status='error'`` in the
    ``cloud_connections`` row.
    """


# ----------------------------- value objects -------------------------------


@dataclass(frozen=True)
class CloudFile:
    """Provider-agnostic file descriptor."""

    id: str
    name: str
    path: str | None = None
    size_bytes: int | None = None
    mime_type: str | None = None
    is_folder: bool = False
    modified_at: datetime | None = None
    web_url: str | None = None


@dataclass(frozen=True)
class CloudUsage:
    """Per-account quota snapshot.  All fields are best-effort — some
    providers don't expose total quota at all (Slack), and ``used_bytes``
    may lag by a few minutes (Drive, Box)."""

    used_bytes: int | None = None
    total_bytes: int | None = None
    object_count: int | None = None


@dataclass(frozen=True)
class CloudReadResult:
    """Return type of ``read_resource``.  Either ``text`` is populated
    (UTF-8 decodable content the LLM can reason over) or ``binary_url``
    is set, signalling that the content should be handed off to the
    ``file_delivery`` tool rather than embedded in the agent turn."""

    file: CloudFile
    text: str | None = None
    binary_url: str | None = None


# ----------------------------- protocol ------------------------------------


@runtime_checkable
class CloudIntegration(Protocol):
    """The contract every provider adapter MUST satisfy.

    All methods take the access token implicitly via the adapter's
    constructor — the OAuth flow + repository layer is responsible for
    handing each adapter instance a fresh, refreshed access token before
    it's called.  Adapters MUST NOT cache tokens across calls; build a
    fresh adapter per LLM-tool invocation.
    """

    provider: ClassVar[str]
    """Stable identifier matching ``cloud_provider_enum`` values."""

    kind: ClassVar[ProviderKind]
    """Storage providers expose full CRUD; collab providers don't."""

    scopes: ClassVar[tuple[str, ...]]
    """Scope strings requested at OAuth time.  Order is significant for
    some providers (Google) but cosmetic for others."""

    async def list_resources(
        self, parent_id: str | None = None, *, limit: int = 100
    ) -> list[CloudFile]:
        """List files / repos / channels under ``parent_id``.

        ``parent_id=None`` means the provider's natural root (Drive
        ``root``, Dropbox ``/``, GitHub user's repos, Slack workspace
        channels).
        """

    async def read_resource(self, resource_id: str) -> CloudReadResult:
        """Fetch a single resource by provider-native id."""

    async def write_resource(
        self,
        *,
        parent_id: str,
        name: str,
        content: bytes,
        mime_type: str | None = None,
    ) -> CloudFile:
        """Create a new resource under ``parent_id``.

        Collab providers raise ``NotImplementedError`` — they have
        specialized creation paths (GitHub PRs, Slack messages) exposed
        as their own LLM tools.
        """

    async def search(
        self, query: str, *, limit: int = 20
    ) -> list[CloudFile]:
        """Full-text / metadata search across the user's namespace."""

    async def get_usage(self) -> CloudUsage:
        """Quota snapshot.  Returns an empty ``CloudUsage`` if the
        provider doesn't expose quota (Slack, GitHub)."""


# ------------------------ auto-registration hook ---------------------------


# A module-level registry that I3+ provider modules populate via a
# decorator. We pre-create the slot here so importing this module is
# enough to discover whatever providers have already been loaded.
_REGISTRY: dict[str, type] = {}


def register_provider(cls: type) -> type:
    """Class decorator: register a provider adapter under its ``provider``
    attribute.  Idempotent: re-registering the same name overwrites."""
    name = getattr(cls, "provider", None)
    if not name:
        raise IntegrationError(
            f"{cls.__name__} missing required 'provider' class attribute"
        )
    _REGISTRY[name] = cls
    return cls


def get_provider_class(name: str) -> type:
    """Lookup helper used by the OAuth router + tool layer."""
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        raise IntegrationError(
            f"unknown provider '{name}'; registered: {sorted(_REGISTRY)}"
        ) from exc


def registered_providers() -> tuple[str, ...]:
    """Snapshot of currently-registered providers (sorted, stable)."""
    return tuple(sorted(_REGISTRY))
