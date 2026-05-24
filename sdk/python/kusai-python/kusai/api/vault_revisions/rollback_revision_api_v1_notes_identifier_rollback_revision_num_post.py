from __future__ import annotations

from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.api_error import ApiError
from ...models.http_validation_error import HTTPValidationError
from ...models.rolled_back_response import RolledBackResponse
from ...types import UNSET, Response, Unset


def _get_kwargs(
    identifier: str,
    revision_num: int,
    *,
    authorization: None | str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/v1/notes/{identifier}/rollback/{revision_num}".format(
            identifier=quote(str(identifier), safe=""),
            revision_num=quote(str(revision_num), safe=""),
        ),
    }

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> ApiError | HTTPValidationError | RolledBackResponse | None:
    if response.status_code == 200:
        response_200 = RolledBackResponse.from_dict(response.json())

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
) -> Response[ApiError | HTTPValidationError | RolledBackResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    identifier: str,
    revision_num: int,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | RolledBackResponse]:
    r"""Rollback Revision

     Rollback the note's body to ``revision_num``.

    Internally implemented as an ``update_note`` whose payload is the
    target revision's body, so all normal-edit invariants apply
    (optimistic lock, pre-rollback snapshot captured, RAG/link reindex,
    per-tier revision pruning). The note's revision counter bumps
    monotonically — rolling back to rev 3 does NOT reset the counter
    to 3, it increments to current + 1 and records \"this snapshot =
    pre-rollback body\", so forward-rollback stays possible.

    Args:
        identifier (str):
        revision_num (int):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | RolledBackResponse]
    """

    kwargs = _get_kwargs(
        identifier=identifier,
        revision_num=revision_num,
        authorization=authorization,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    identifier: str,
    revision_num: int,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | RolledBackResponse | None:
    r"""Rollback Revision

     Rollback the note's body to ``revision_num``.

    Internally implemented as an ``update_note`` whose payload is the
    target revision's body, so all normal-edit invariants apply
    (optimistic lock, pre-rollback snapshot captured, RAG/link reindex,
    per-tier revision pruning). The note's revision counter bumps
    monotonically — rolling back to rev 3 does NOT reset the counter
    to 3, it increments to current + 1 and records \"this snapshot =
    pre-rollback body\", so forward-rollback stays possible.

    Args:
        identifier (str):
        revision_num (int):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | RolledBackResponse
    """

    return sync_detailed(
        identifier=identifier,
        revision_num=revision_num,
        client=client,
        authorization=authorization,
    ).parsed


async def asyncio_detailed(
    identifier: str,
    revision_num: int,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | RolledBackResponse]:
    r"""Rollback Revision

     Rollback the note's body to ``revision_num``.

    Internally implemented as an ``update_note`` whose payload is the
    target revision's body, so all normal-edit invariants apply
    (optimistic lock, pre-rollback snapshot captured, RAG/link reindex,
    per-tier revision pruning). The note's revision counter bumps
    monotonically — rolling back to rev 3 does NOT reset the counter
    to 3, it increments to current + 1 and records \"this snapshot =
    pre-rollback body\", so forward-rollback stays possible.

    Args:
        identifier (str):
        revision_num (int):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | RolledBackResponse]
    """

    kwargs = _get_kwargs(
        identifier=identifier,
        revision_num=revision_num,
        authorization=authorization,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    identifier: str,
    revision_num: int,
    *,
    client: AuthenticatedClient,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | RolledBackResponse | None:
    r"""Rollback Revision

     Rollback the note's body to ``revision_num``.

    Internally implemented as an ``update_note`` whose payload is the
    target revision's body, so all normal-edit invariants apply
    (optimistic lock, pre-rollback snapshot captured, RAG/link reindex,
    per-tier revision pruning). The note's revision counter bumps
    monotonically — rolling back to rev 3 does NOT reset the counter
    to 3, it increments to current + 1 and records \"this snapshot =
    pre-rollback body\", so forward-rollback stays possible.

    Args:
        identifier (str):
        revision_num (int):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | RolledBackResponse
    """

    return (
        await asyncio_detailed(
            identifier=identifier,
            revision_num=revision_num,
            client=client,
            authorization=authorization,
        )
    ).parsed
