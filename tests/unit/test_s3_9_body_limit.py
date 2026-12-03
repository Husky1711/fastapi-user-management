"""Section 3.9 (unit): the body-size middleware at the ASGI level."""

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
