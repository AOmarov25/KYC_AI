"""KUSai Python SDK — generated from the /api/v1 OpenAPI spec.

Quick start
-----------

    >>> from kusai import AuthenticatedClient
    >>> from kusai.api.vault_notes import (
    ...     list_notes_api_v1_notes_get as list_notes,
    ... )
    >>> client = AuthenticatedClient(
    ...     base_url="https://api.kusai.ai",
    ...     token="ck_live_...",  # from POST /api/v1/api-keys
    ... )
    >>> notes = list_notes.sync(client=client)
    >>> for n in notes.notes:
    ...     print(n.title)

Every operation module exposes four callables:
``sync`` / ``sync_detailed`` for blocking use, ``asyncio`` /
``asyncio_detailed`` for ``async def`` callers. ``_detailed`` variants
return the full httpx Response (status code + headers + parsed body);
the non-detailed ones return just the parsed body.
"""

from __future__ import annotations

from .client import AuthenticatedClient, Client

__version__ = "0.1.0"

__all__ = (
    "AuthenticatedClient",
    "Client",
    "__version__",
)
