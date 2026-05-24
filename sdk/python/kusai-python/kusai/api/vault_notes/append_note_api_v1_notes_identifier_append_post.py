from __future__ import annotations

from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.api_error import ApiError
from ...models.http_validation_error import HTTPValidationError
from ...models.note_append import NoteAppend
from ...models.note_response import NoteResponse
from ...types import UNSET, Response, Unset


def _get_kwargs(
    identifier: str,
    *,
    body: NoteAppend,
    authorization: None | str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/v1/notes/{identifier}/append".format(
            identifier=quote(str(identifier), safe=""),
        ),
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> ApiError | HTTPValidationError | NoteResponse | None:
    if response.status_code == 200:
        response_200 = NoteResponse.from_dict(response.json())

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
) -> Response[ApiError | HTTPValidationError | NoteResponse]:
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
    body: NoteAppend,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | NoteResponse]:
    r"""Append Note

     Append text to an existing note.

        Implemented on top of update_note so optimistic locking, pre-update
        snapshots, RAG/link reindex and revision pruning all still apply.
        The caller passes the current revision; the server reads the note
        body (via read_note_file) and writes body + \"
    \" + text.

    Args:
        identifier (str):
        authorization (None | str | Unset):
        body (NoteAppend):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | NoteResponse]
    """

    kwargs = _get_kwargs(
        identifier=identifier,
        body=body,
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
    body: NoteAppend,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | NoteResponse | None:
    r"""Append Note

     Append text to an existing note.

        Implemented on top of update_note so optimistic locking, pre-update
        snapshots, RAG/link reindex and revision pruning all still apply.
        The caller passes the current revision; the server reads the note
        body (via read_note_file) and writes body + \"
    \" + text.

    Args:
        identifier (str):
        authorization (None | str | Unset):
        body (NoteAppend):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | NoteResponse
    """

    return sync_detailed(
        identifier=identifier,
        client=client,
        body=body,
        authorization=authorization,
    ).parsed


async def asyncio_detailed(
    identifier: str,
    *,
    client: AuthenticatedClient,
    body: NoteAppend,
    authorization: None | str | Unset = UNSET,
) -> Response[ApiError | HTTPValidationError | NoteResponse]:
    r"""Append Note

     Append text to an existing note.

        Implemented on top of update_note so optimistic locking, pre-update
        snapshots, RAG/link reindex and revision pruning all still apply.
        The caller passes the current revision; the server reads the note
        body (via read_note_file) and writes body + \"
    \" + text.

    Args:
        identifier (str):
        authorization (None | str | Unset):
        body (NoteAppend):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ApiError | HTTPValidationError | NoteResponse]
    """

    kwargs = _get_kwargs(
        identifier=identifier,
        body=body,
        authorization=authorization,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    identifier: str,
    *,
    client: AuthenticatedClient,
    body: NoteAppend,
    authorization: None | str | Unset = UNSET,
) -> ApiError | HTTPValidationError | NoteResponse | None:
    r"""Append Note

     Append text to an existing note.

        Implemented on top of update_note so optimistic locking, pre-update
        snapshots, RAG/link reindex and revision pruning all still apply.
        The caller passes the current revision; the server reads the note
        body (via read_note_file) and writes body + \"
    \" + text.

    Args:
        identifier (str):
        authorization (None | str | Unset):
        body (NoteAppend):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ApiError | HTTPValidationError | NoteResponse
    """

    return (
        await asyncio_detailed(
            identifier=identifier,
            client=client,
            body=body,
            authorization=authorization,
        )
    ).parsed
