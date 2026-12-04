"""Section 3.9: request bodies are limited before they are read whole (security audit run 2)."""

from collections.abc import AsyncIterator

import pytest
from httpx import Response
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.api import api_client
from tests.db import SERVICES

pytestmark = SERVICES
LOGIN = "/api/v1/auth/login"
LIMIT = 64 * 1024  # the default REQUEST__MAX_BODY_BYTES


def _too_large(response: Response) -> None:
    assert response.status_code == 413
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "request.too_large"
    assert response.headers["cache-control"] == "no-store"


async def test_s3_9_01_a_declared_oversized_body_is_refused_before_reading(
    db_connection: AsyncConnection,
) -> None:
    body = b'{"email":"a@example.com","password":"' + b"x" * (LIMIT + 1) + b'"}'
    async with api_client(db_connection) as http:
        response = await http.post(
            LOGIN, content=body, headers={"content-type": "application/json"}
        )
    _too_large(response)


async def test_s3_9_02_a_streamed_body_without_length_is_counted(
    db_connection: AsyncConnection,
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"email":"a@example.com","password":"'
        for _ in range(LIMIT // 1024 + 2):
            yield b"x" * 1024
        yield b'"}'

    async with api_client(db_connection) as http:
        response = await http.post(
            LOGIN, content=chunks(), headers={"content-type": "application/json"}
        )
    _too_large(response)


@pytest.mark.parametrize("size", [LIMIT - 200, 2048])
async def test_s3_9_03_bodies_within_the_limit_are_processed_normally(
    db_connection: AsyncConnection, size: int
) -> None:
    password = "x" * size
    async with api_client(db_connection) as http:
        response = await http.post(LOGIN, json={"email": "a@example.com", "password": password})
    assert response.status_code == 422  # the schema's own 1024 cap, not the body limit
    assert response.json()["code"] == "request.validation_failed"
