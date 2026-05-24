from __future__ import annotations

from http import HTTPStatus
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.api_error import ApiError
from ...models.api_key_revoked_response import ApiKeyRevokedResponse
from ...models.http_validation_error import HTTPValidationError
from ...types import UNSET, Response, Unset


def _get_kwargs(
    key_id: UUID,
    *,
    authorization: None | str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    _kwargs: dict[str, Any] = {
        "method": "delete",
        "url": "/api/v1/api-keys/{key_id}".format(
            key_id=quote(str(key_id), safe=""),
        ),
    }

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> ApiError | ApiKeyRevokedResponse | HTTPValidationError | None:
    if response.status_code == 200:
        response_200 = ApiKeyRevokedResponse.from_dict(response.json())

        return response_200

    if response.status_code == 401:
        response_401 = ApiError.from_dict(response.json())

        return response_401

    if response.status_code == 403:
        response_403 = ApiError.from_dict(response.json())

        return response_403

    if response.status_code == 404:
        response_404 = ApiError.from_dict(response.json())

        return response_404

    if response.status_code == 422:
        response_422 = HTTPValidationError.from_dict(response.json())

        return response_422

    if response.status_code == 429:
        response_429 = ApiError.from_dict(response.json())

        return response_429

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> Response[ApiError | ApiKeyRevokedResponse | HTTPValidationError]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    key_id: UUID,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | ApiKeyRevokedResponse | HTTPValidationError]:
    """Revoke Api Key

     Revoke a key by setting ``revoked_at``.

    Cross-user revokes 404 for the same existence-leak reason as the
    note endpoints. Already-revoked keys also 404 (they don't appear
    in the ``revoked_at IS NULL`` filter).

    Args:
        key_id (UUID):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | ApiKeyRevokedResponse | HTTPValidationError]
    """

    kwargs = _get_kwargs(
        key_id=key_id,
        authorization=authorization,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    key_id: UUID,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> ApiError | ApiKeyRevokedResponse | HTTPValidationError | None:
    """Revoke Api Key

     Revoke a key by setting ``revoked_at``.

    Cross-user revokes 404 for the same existence-leak reason as the
    note endpoints. Already-revoked keys also 404 (they don't appear
    in the ``revoked_at IS NULL`` filter).

    Args:
        key_id (UUID):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | ApiKeyRevokedResponse | HTTPValidationError
    """

    return sync_detailed(
        key_id=key_id,
        client=client,
        authorization=authorization,
    ).parsed


async def asyncio_detailed(
    key_id: UUID,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | ApiKeyRevokedResponse | HTTPValidationError]:
    """Revoke Api Key

     Revoke a key by setting ``revoked_at``.

    Cross-user revokes 404 for the same existence-leak reason as the
    note endpoints. Already-revoked keys also 404 (they don't appear
    in the ``revoked_at IS NULL`` filter).

    Args:
        key_id (UUID):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | ApiKeyRevokedResponse | HTTPValidationError]
    """

    kwargs = _get_kwargs(
        key_id=key_id,
        authorization=authorization,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    key_id: UUID,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> ApiError | ApiKeyRevokedResponse | HTTPValidationError | None:
    """Revoke Api Key

     Revoke a key by setting ``revoked_at``.

    Cross-user revokes 404 for the same existence-leak reason as the
    note endpoints. Already-revoked keys also 404 (they don't appear
    in the ``revoked_at IS NULL`` filter).

    Args:
        key_id (UUID):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | ApiKeyRevokedResponse | HTTPValidationError
    """

    return (
        await asyncio_detailed(
            key_id=key_id,
            client=client,
            authorization=authorization,
        )
    ).parsed
