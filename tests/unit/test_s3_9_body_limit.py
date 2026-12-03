"""Section 3.9 (unit): the body-size middleware at the ASGI level."""

import pytest
from starlette.types import Message, Receive, Scope, Send

from app.core.middleware import BodySizeLimitMiddleware


async def test_s3_9_04_a_disconnect_while_reading_reaches_the_app_and_small_bodies_replay() -> None:
    seen: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            seen.append(message)
            if message["type"] != "http.request" or not message.get("more_body"):
                return

    incoming: list[Message] = [
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def receive() -> Message:
        return incoming.pop(0)

    async def send(_: Message) -> None:
        raise AssertionError("nothing should be sent")

    scope: Scope = {"type": "http", "method": "POST", "headers": []}
    await BodySizeLimitMiddleware(app, max_bytes=1024)(scope, receive, send)
    assert seen == [
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.disconnect"},
    ]


LIMIT = 64


def _scope(content_length: str | None = None) -> Scope:
    headers = (
        [] if content_length is None else [(b"content-length", content_length.encode("latin-1"))]
    )
    return {"type": "http", "method": "POST", "path": "/", "headers": headers}


async def _run(scope: Scope, receive: Receive) -> tuple[bytes | None, list[Message]]:
    """The body the app read (None if it never ran) and what was sent to the client."""
    read: list[bytes] = []
    ran = False
    sent: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal ran
        ran = True
        while True:
            message = await receive()
            read.append(message.get("body", b""))
            if not message.get("more_body"):
                return

    async def send(message: Message) -> None:
        sent.append(message)

    await BodySizeLimitMiddleware(app, max_bytes=LIMIT)(scope, receive, send)
    return (b"".join(read) if ran else None), sent


def _feeding(body: bytes, chunk: int = 16) -> Receive:
    parts = [body[i : i + chunk] for i in range(0, len(body), chunk)] or [b""]
    incoming: list[Message] = [
        {"type": "http.request", "body": part, "more_body": n < len(parts) - 1}
        for n, part in enumerate(parts)
    ]

    async def receive() -> Message:
        return incoming.pop(0)

    return receive


async def test_s3_9_06_a_declared_length_over_the_limit_is_refused_without_reading() -> None:
    """Review round 7, L1: the Content-Length path, not the counting one, refuses it."""

    async def receive() -> Message:
        raise AssertionError("the body must not be read")

    body, sent = await _run(_scope(str(LIMIT + 1)), receive)
    assert body is None
    assert sent[0]["status"] == 413


@pytest.mark.parametrize("declared", [True, False])
@pytest.mark.parametrize(("size", "allowed"), [(LIMIT, True), (LIMIT + 1, False)])
async def test_s3_9_07_exactly_the_limit_passes_and_one_byte_more_is_refused(
    declared: bool, size: int, allowed: bool
) -> None:
    payload = b"x" * size
    body, sent = await _run(_scope(str(size) if declared else None), _feeding(payload))
    if allowed:
        assert (body, sent) == (payload, [])
    else:
        assert (body, sent[0]["status"]) == (None, 413)


@pytest.mark.parametrize("header", ["²", "abc", "-1", "1e3", " 12", ""])
async def test_s3_9_08_a_content_length_that_is_not_a_plain_number_is_counted_instead(
    header: str,
) -> None:
    """Review round 7, L2: "²" passes `str.isdigit` but not `int`; such headers fall through
    to counting the bytes actually received, never to a 500."""
    small, big = b"x" * 8, b"x" * (LIMIT + 1)
    small_body, small_sent = await _run(_scope(header), _feeding(small))
    big_body, big_sent = await _run(_scope(header), _feeding(big))
    assert (small_body, small_sent) == (small, [])
    assert (big_body, big_sent[0]["status"]) == (None, 413)


async def test_s3_9_10_a_content_length_with_thousands_of_digits_is_413_not_500() -> None:
    """Review round 8, L3: `int()` refuses strings over 4300 digits. A huge declared length
    is over the limit without converting it; leading zeros don't make a small one huge."""

    async def receive() -> Message:
        raise AssertionError("the body must not be read")

    huge_body, huge_sent = await _run(_scope("9" * 5000), receive)
    small = b"x" * 8
    padded_body, padded_sent = await _run(_scope("0" * 5000 + "8"), _feeding(small))
    assert (huge_body, huge_sent[0]["status"]) == (None, 413)
    assert (padded_body, padded_sent) == (small, [])
