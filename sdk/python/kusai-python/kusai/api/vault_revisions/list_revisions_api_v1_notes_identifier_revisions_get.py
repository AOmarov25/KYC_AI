from __future__ import annotations

from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.api_error import ApiError
from ...models.http_validation_error import HTTPValidationError
from ...models.revisions_list_response import RevisionsListResponse
from ...types import UNSET, Response, Unset


def _get_kwargs(
    identifier: str,
    *,
    limit: int | Unset = 50,
    authorization: None | str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    params: dict[str, Any] = {}

    params["limit"] = limit

    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}

    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/v1/notes/{identifier}/revisions".format(
            identifier=quote(str(identifier), safe=""),
        ),
        "params": params,
    }

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> ApiError | HTTPValidationError | RevisionsListResponse | None:
    if response.status_code == 200:
        response_200 = RevisionsListResponse.from_dict(response.json())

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
) -> Response[ApiError | HTTPValidationError | RevisionsListResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    identifier: str,
    *,
    client: AuthenticatedClient,
    limit: int | Unset = 50,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | RevisionsListResponse]:
    """List Revisions

    Args:
        identifier (str):
        limit (int | Unset):  Default: 50.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | RevisionsListResponse]
    """

    kwargs = _get_kwargs(
        identifier=identifier,
        limit=limit,
        authorization=authorization,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    identifier: str,
    *,
    client: AuthenticatedClient,
    limit: int | Unset = 50,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | RevisionsListResponse | None:
    """List Revisions

    Args:
        identifier (str):
        limit (int | Unset):  Default: 50.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | RevisionsListResponse
    """

    return sync_detailed(
        identifier=identifier,
        client=client,
        limit=limit,
        authorization=authorization,
    ).parsed


async def asyncio_detailed(
    identifier: str,
    *,
    client: AuthenticatedClient,
    limit: int | Unset = 50,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | RevisionsListResponse]:
    """List Revisions

    Args:
        identifier (str):
        limit (int | Unset):  Default: 50.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | RevisionsListResponse]
    """

    kwargs = _get_kwargs(
        identifier=identifier,
        limit=limit,
        authorization=authorization,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    identifier: str,
    *,
    client: AuthenticatedClient,
    limit: int | Unset = 50,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | RevisionsListResponse | None:
    """List Revisions

    Args:
        identifier (str):
        limit (int | Unset):  Default: 50.
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | RevisionsListResponse
    """

    return (
        await asyncio_detailed(
            identifier=identifier,
            client=client,
            limit=limit,
            authorization=authorization,
        )
    ).parsed
