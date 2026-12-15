from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from config import Config

MOBILE_SESSION_COOKIE = "oa_mobile_sid"
MOBILE_SESSION_QUERY_PARAM = "mobile_sid"
MOBILE_SESSION_HEADER = "X-Mobile-Session"
MOBILE_SESSION_SALT = "mobile-session"
MOBILE_SESSION_MAX_AGE_SECONDS = 3 * 60 * 60


def _get_serializer() -> URLSafeTimedSerializer:
    """Создает сериализатор для подписи mobile_sid."""
    return URLSafeTimedSerializer(Config.SECRET_KEY, salt=MOBILE_SESSION_SALT)


def create_mobile_session_token(
    *,
    portal_id: int,
    user_id: int,
    member_id: str,
    csrf_token: str,
) -> str:
    """Создает подписанный токен мобильной сессии."""
    serializer = _get_serializer()
    return serializer.dumps(
        {
            "portal_id": portal_id,
            "user_id": user_id,
            "member_id": member_id,
            "csrf_token": csrf_token,
        }
    )


def decode_mobile_session_token(token: str) -> dict | None:
    """Декодирует подписанный токен мобильной сессии."""
    serializer = _get_serializer()
    try:
        return serializer.loads(token, max_age=MOBILE_SESSION_MAX_AGE_SECONDS)
    except (BadSignature, SignatureExpired):
        return None


def append_mobile_sid_to_url(url: str, mobile_sid: str | None) -> str:
    """Добавляет mobile_sid к внутреннему URL, если токен доступен."""
    if not mobile_sid:
        return url

    parts = urlsplit(url)
    query = [
        item
        for item in parse_qsl(parts.query, keep_blank_values=True)
        if item[0] != MOBILE_SESSION_QUERY_PARAM
    ]
    query.append((MOBILE_SESSION_QUERY_PARAM, mobile_sid))
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(query),
            parts.fragment,
        )
    )
