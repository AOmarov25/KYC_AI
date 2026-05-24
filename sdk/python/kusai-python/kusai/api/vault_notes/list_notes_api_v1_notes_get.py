from __future__ import annotations

from http import HTTPStatus
from typing import Any

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.api_error import ApiError
from ...models.http_validation_error import HTTPValidationError
from ...models.note_list_response import NoteListResponse
from ...types import UNSET, Response, Unset


def _get_kwargs(
    *,
    page: int | Unset = 1,
    page_size: int | Unset = 20,
    folder: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    params: dict[str, Any] = {}

    params["page"] = page

    params["page_size"] = page_size

    json_folder: None | str | Unset
    if isinstance(folder, Unset):
        json_folder = UNSET
    else:
        json_folder = folder
    params["folder"] = json_folder

    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}

    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/v1/notes",
        "params": params,
    }

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> ApiError | HTTPValidationError | NoteListResponse | None:
    if response.status_code == 200:
        response_200 = NoteListResponse.from_dict(response.json())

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
) -> Response[ApiError | HTTPValidationError | NoteListResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    page: int | Unset = 1,
    page_size: int | Unset = 20,
    folder: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | NoteListResponse]:
    """List Notes

     List the authenticated user's notes (live, non-deleted).

    ``folder`` query param: omit for all notes; pass an empty string
    to filter to inbox (folder IS NULL); any other string matches
    exactly (caller is expected to have normalised it).

    Args:
        page (int | Unset):  Default: 1.
        page_size (int | Unset):  Default: 20.
        folder (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | NoteListResponse]
    """

    kwargs = _get_kwargs(
        page=page,
        page_size=page_size,
        folder=folder,
        authorization=authorization,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient,
    page: int | Unset = 1,
    page_size: int | Unset = 20,
    folder: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | NoteListResponse | None:
    """List Notes

     List the authenticated user's notes (live, non-deleted).

    ``folder`` query param: omit for all notes; pass an empty string
    to filter to inbox (folder IS NULL); any other string matches
    exactly (caller is expected to have normalised it).

    Args:
        page (int | Unset):  Default: 1.
        page_size (int | Unset):  Default: 20.
        folder (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | NoteListResponse
    """

    return sync_detailed(
        client=client,
        page=page,
        page_size=page_size,
        folder=folder,
        authorization=authorization,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    page: int | Unset = 1,
    page_size: int | Unset = 20,
    folder: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | NoteListResponse]:
    """List Notes

     List the authenticated user's notes (live, non-deleted).

    ``folder`` query param: omit for all notes; pass an empty string
    to filter to inbox (folder IS NULL); any other string matches
    exactly (caller is expected to have normalised it).

    Args:
        page (int | Unset):  Default: 1.
        page_size (int | Unset):  Default: 20.
        folder (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | NoteListResponse]
    """

    kwargs = _get_kwargs(
        page=page,
        page_size=page_size,
        folder=folder,
        authorization=authorization,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    page: int | Unset = 1,
    page_size: int | Unset = 20,
    folder: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | NoteListResponse | None:
    """List Notes

     List the authenticated user's notes (live, non-deleted).

    ``folder`` query param: omit for all notes; pass an empty string
    to filter to inbox (folder IS NULL); any other string matches
    exactly (caller is expected to have normalised it).

    Args:
        page (int | Unset):  Default: 1.
        page_size (int | Unset):  Default: 20.
        folder (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | NoteListResponse
    """

    return (
        await asyncio_detailed(
            client=client,
            page=page,
            page_size=page_size,
            folder=folder,
            authorization=authorization,
        )
    ).parsed
