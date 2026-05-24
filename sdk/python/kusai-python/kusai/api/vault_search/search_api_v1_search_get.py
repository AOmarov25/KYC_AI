from __future__ import annotations

from http import HTTPStatus
from typing import Any

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.api_error import ApiError
from ...models.http_validation_error import HTTPValidationError
from ...models.search_response import SearchResponse
from ...types import UNSET, Response, Unset


def _get_kwargs(
    *,
    q: str,
    top_k: int | Unset = 10,
    authorization: None | str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    params: dict[str, Any] = {}

    params["q"] = q

    params["top_k"] = top_k

    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}

    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/v1/search",
        "params": params,
    }

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> ApiError | HTTPValidationError | SearchResponse | None:
    if response.status_code == 200:
        response_200 = SearchResponse.from_dict(response.json())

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
) -> Response[ApiError | HTTPValidationError | SearchResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    q: str,
    top_k: int | Unset = 10,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | SearchResponse]:
    """Search

     Hybrid search across the authenticated user's vault.

    Empty query → 400 invalid_query. ``top_k`` is clamped to [1, 50]
    by the repo layer; we also reject top_k<1 here to surface the
    error early.

    Args:
        q (str):
        top_k (int | Unset):  Default: 10.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | SearchResponse]
    """

    kwargs = _get_kwargs(
        q=q,
        top_k=top_k,
        authorization=authorization,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient,
    q: str,
    top_k: int | Unset = 10,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | SearchResponse | None:
    """Search

     Hybrid search across the authenticated user's vault.

    Empty query → 400 invalid_query. ``top_k`` is clamped to [1, 50]
    by the repo layer; we also reject top_k<1 here to surface the
    error early.

    Args:
        q (str):
        top_k (int | Unset):  Default: 10.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | SearchResponse
    """

    return sync_detailed(
        client=client,
        q=q,
        top_k=top_k,
        authorization=authorization,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    q: str,
    top_k: int | Unset = 10,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | SearchResponse]:
    """Search

     Hybrid search across the authenticated user's vault.

    Empty query → 400 invalid_query. ``top_k`` is clamped to [1, 50]
    by the repo layer; we also reject top_k<1 here to surface the
    error early.

    Args:
        q (str):
        top_k (int | Unset):  Default: 10.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | SearchResponse]
    """

    kwargs = _get_kwargs(
        q=q,
        top_k=top_k,
        authorization=authorization,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    q: str,
    top_k: int | Unset = 10,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | SearchResponse | None:
    """Search

     Hybrid search across the authenticated user's vault.

    Empty query → 400 invalid_query. ``top_k`` is clamped to [1, 50]
    by the repo layer; we also reject top_k<1 here to surface the
    error early.

    Args:
        q (str):
        top_k (int | Unset):  Default: 10.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | SearchResponse
    """

    return (
        await asyncio_detailed(
            client=client,
            q=q,
            top_k=top_k,
            authorization=authorization,
        )
    ).parsed
