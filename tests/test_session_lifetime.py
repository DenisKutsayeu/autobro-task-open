import unittest
from unittest.mock import patch

from starlette.middleware.sessions import SessionMiddleware

from helpers import mobile_session
from main import app


class _RecordingSerializer:
    def __init__(self) -> None:
        self.max_age: int | None = None

    def loads(self, token: str, *, max_age: int) -> dict:
        self.max_age = max_age
        return {"token": token}


class SessionLifetimeTest(unittest.TestCase):
    def test_mobile_token_decode_uses_three_hours(self):
        serializer = _RecordingSerializer()

        with patch.object(
            mobile_session,
            "_get_serializer",
            return_value=serializer,
        ):
            payload = mobile_session.decode_mobile_session_token("signed-token")

        self.assertEqual(payload, {"token": "signed-token"})
        self.assertEqual(serializer.max_age, 3 * 60 * 60)

    def test_session_middleware_uses_same_three_hour_lifetime(self):
        session_middleware = next(
            middleware
            for middleware in app.user_middleware
            if middleware.cls is SessionMiddleware
        )

        self.assertEqual(
            session_middleware.kwargs["max_age"],
            mobile_session.MOBILE_SESSION_MAX_AGE_SECONDS,
        )
        self.assertEqual(session_middleware.kwargs["max_age"], 3 * 60 * 60)


if __name__ == "__main__":
    unittest.main()
