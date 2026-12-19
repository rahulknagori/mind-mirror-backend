"""Build driver-specific database URLs from a single DATABASE_URL.

The app uses asyncpg and Alembic uses psycopg2, and the two drivers spell the
SSL option differently (asyncpg: ``ssl=...``, psycopg2/libpq: ``sslmode=...``).
Hosted Postgres providers like Neon also add ``channel_binding=require``, which
asyncpg rejects. These helpers accept a URL with any of those options and
return a URL each driver understands.
"""
from sqlalchemy.engine import URL, make_url

_SSL_PARAMS = ("sslmode", "ssl", "channel_binding")
_DISABLED = {"disable", "false", "0", "off", "no"}


def _ssl_mode(url: URL) -> str | None:
    """Return the requested SSL mode (e.g. 'require'), or None if not requested."""
    value = url.query.get("sslmode") or url.query.get("ssl")
    if isinstance(value, tuple):
        value = value[-1]
    if not value or value.lower() in _DISABLED:
        return None
    if value.lower() in {"true", "1", "on", "yes"}:
        return "require"
    return value


def async_db_url(raw: str) -> tuple[URL, dict]:
    """URL and connect_args for create_async_engine (asyncpg)."""
    url = make_url(raw)
    mode = _ssl_mode(url)
    url = url.set(drivername="postgresql+asyncpg").difference_update_query(_SSL_PARAMS)
    connect_args = {"ssl": mode} if mode else {}
    return url, connect_args


def sync_db_url(raw: str) -> URL:
    """URL for a sync engine (psycopg2), e.g. Alembic."""
    url = make_url(raw)
    mode = _ssl_mode(url)
    url = url.set(drivername="postgresql+psycopg2").difference_update_query(_SSL_PARAMS)
    if mode:
        url = url.update_query_dict({"sslmode": mode})
    return url
