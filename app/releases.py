"""Rate-limited public GitHub release checks shared through Redis."""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import requests
from redis import Redis

PUBLIC_REPOSITORY = "TK-Ryuzaki/radis-3d-cost"
PUBLIC_RELEASES_API_URL = f"https://api.github.com/repos/{PUBLIC_REPOSITORY}/releases/latest"
PUBLIC_RELEASES_TAG_PREFIX = f"/{PUBLIC_REPOSITORY}/releases/tag/"
PUBLIC_LICENSE_URL = "https://polyformproject.org/licenses/noncommercial/1.0.0/"
RELEASE_STATE_KEY = "radis:public-release:state"
RELEASE_LOCK_KEY = "radis:public-release:lock"
RELEASE_CHECK_INTERVAL = 6 * 60 * 60
RELEASE_RETRY_BASE = RELEASE_CHECK_INTERVAL
RELEASE_RETRY_MAX = 24 * 60 * 60
RELEASE_CACHE_TTL = 90 * 24 * 60 * 60
RELEASE_LOCK_TTL = 90
WEB_CACHE_TTL = 30
LOGGER = logging.getLogger("radis.releases")
_WEB_CACHE_LOCK = threading.Lock()
_WEB_CACHE_EXPIRES_AT = 0.0
_WEB_CACHE_VALUE: dict[str, Any] | None = None


def _version_tuple(value: str) -> tuple[int, int, int] | None:
    import re

    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?", value.strip())
    return tuple(int(part) for part in match.groups()) if match else None


def public_release_url(version: str) -> str:
    """Return this installation's release notes URL for a valid version."""
    value = str(version or "").strip()
    if not _version_tuple(value):
        return ""
    normalized = value[1:] if value.startswith("v") else value
    return f"https://github.com/{PUBLIC_REPOSITORY}/releases/tag/v{normalized}"


def _new_redis_connection() -> Redis:
    url = os.getenv("REDIS_URL", "redis://redis:6379/0")
    return Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)


def _decode_state(raw: bytes | str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _read_state(connection: Redis) -> dict[str, Any]:
    return _decode_state(connection.get(RELEASE_STATE_KEY))


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _validated_release(state: dict[str, Any]) -> dict[str, Any] | None:
    latest = str(state.get("latest_version") or "").strip()
    release_url = str(state.get("release_url") or "").strip()
    try:
        parsed_url = urlsplit(release_url)
    except ValueError:
        return None
    if (not _version_tuple(latest) or parsed_url.scheme != "https"
            or parsed_url.hostname != "github.com" or parsed_url.username
            or parsed_url.password or parsed_url.path != f"{PUBLIC_RELEASES_TAG_PREFIX}{latest}"):
        return None
    return {
        "latest_version": latest.lstrip("v"),
        "release_url": release_url,
        "check_status": "available" if state.get("check_status") == "available" else "unavailable",
    }


def read_public_release_cache(connection: Redis | None = None) -> dict[str, Any] | None:
    """Return validated release metadata from Redis, never contacting GitHub.

    Web processes briefly cache this tiny value to avoid opening a Redis
    connection for every anonymous footer request. Worker callers can pass an
    explicit connection and always get the current Redis value.
    """
    global _WEB_CACHE_EXPIRES_AT, _WEB_CACHE_VALUE
    if connection is None:
        now = time.monotonic()
        if now < _WEB_CACHE_EXPIRES_AT:
            return dict(_WEB_CACHE_VALUE) if _WEB_CACHE_VALUE else None
        with _WEB_CACHE_LOCK:
            now = time.monotonic()
            if now < _WEB_CACHE_EXPIRES_AT:
                return dict(_WEB_CACHE_VALUE) if _WEB_CACHE_VALUE else None
            client: Redis | None = None
            try:
                client = _new_redis_connection()
                release = _validated_release(_read_state(client))
            except Exception:
                LOGGER.debug("Le cache Redis des versions publiques est momentanément indisponible", exc_info=True)
                release = None
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
            _WEB_CACHE_VALUE = release
            _WEB_CACHE_EXPIRES_AT = time.monotonic() + WEB_CACHE_TTL
            return dict(release) if release else None

    try:
        return _validated_release(_read_state(connection))
    except Exception:
        LOGGER.debug("Le cache Redis des versions publiques est momentanément indisponible", exc_info=True)
        return None


def _retry_after_seconds(headers: Any, now: float) -> int | None:
    retry_after = str(headers.get("Retry-After") or "").strip()
    if retry_after:
        try:
            return max(60, min(RELEASE_RETRY_MAX, int(float(retry_after))))
        except (ValueError, OverflowError):
            try:
                retry_time = parsedate_to_datetime(retry_after)
                if retry_time.tzinfo is None:
                    retry_time = retry_time.replace(tzinfo=timezone.utc)
                return max(60, min(RELEASE_RETRY_MAX, int(retry_time.timestamp() - now)))
            except (TypeError, ValueError, OverflowError):
                pass

    if str(headers.get("X-RateLimit-Remaining") or "").strip() == "0":
        try:
            reset_at = float(headers.get("X-RateLimit-Reset"))
            if reset_at > now:
                return max(60, min(RELEASE_RETRY_MAX, int(reset_at - now)))
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def _release_payload(release: Any) -> tuple[str, str]:
    if not isinstance(release, dict):
        raise ValueError("Invalid GitHub release response")
    latest = str(release.get("tag_name") or "").strip()
    release_url = str(release.get("html_url") or "").strip()
    parsed_url = urlsplit(release_url)
    if (not _version_tuple(latest) or parsed_url.scheme != "https"
            or parsed_url.hostname != "github.com" or parsed_url.username
            or parsed_url.password or parsed_url.path != f"{PUBLIC_RELEASES_TAG_PREFIX}{latest}"):
        raise ValueError("Invalid GitHub release metadata")
    return latest, release_url


def check_public_release(
    connection: Redis | None = None,
    *,
    now_epoch: float | None = None,
) -> bool:
    """Refresh Redis release metadata, at most every six hours per installation.

    Requests are anonymous and conditional (ETag/Last-Modified). Failures retain
    the last known release and use bounded backoff or GitHub's retry deadline.
    """
    owned_connection = connection is None
    now = float(now_epoch if now_epoch is not None else time.time())
    lock_token = secrets.token_urlsafe(24)
    client = connection
    lock_acquired = False
    try:
        try:
            if client is None:
                client = _new_redis_connection()
            state = _read_state(client)
            if now < _number(state.get("next_check_at")):
                return False
            if not client.set(RELEASE_LOCK_KEY, lock_token, nx=True, ex=RELEASE_LOCK_TTL):
                return False
            lock_acquired = True
            state = _read_state(client)
            if now < _number(state.get("next_check_at")):
                return False
        except Exception:
            LOGGER.warning("Vérification de version ignorée : Redis est indisponible")
            return False

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RADIS-3D-Cost-version-check",
        }
        if state.get("etag"):
            headers["If-None-Match"] = str(state["etag"])
        if state.get("last_modified"):
            headers["If-Modified-Since"] = str(state["last_modified"])

        retry_after: int | None = None
        try:
            response = requests.get(
                PUBLIC_RELEASES_API_URL,
                headers=headers,
                timeout=(3, 6),
                allow_redirects=False,
            )
            if response.status_code == 304:
                if not state.get("latest_version") or not state.get("release_url"):
                    raise ValueError("GitHub returned 304 without a cached release")
                state.update({
                    "check_status": "available",
                    "checked_at": now,
                    "last_success_at": now,
                    "next_check_at": now + RELEASE_CHECK_INTERVAL,
                    "failures": 0,
                })
            elif response.status_code == 200:
                latest, release_url = _release_payload(response.json())
                response_headers = response.headers
                state.update({
                    "latest_version": latest,
                    "release_url": release_url,
                    "etag": str(response_headers.get("ETag") or ""),
                    "last_modified": str(response_headers.get("Last-Modified") or ""),
                    "check_status": "available",
                    "checked_at": now,
                    "last_success_at": now,
                    "next_check_at": now + RELEASE_CHECK_INTERVAL,
                    "failures": 0,
                })
            else:
                retry_after = _retry_after_seconds(response.headers, now)
                raise requests.HTTPError(f"GitHub HTTP {response.status_code}", response=response)
        except Exception as error:
            failures = min(int(_number(state.get("failures"))) + 1, 16)
            exponential_delay = min(RELEASE_RETRY_BASE * (2 ** (failures - 1)), RELEASE_RETRY_MAX)
            retry_delay = max(exponential_delay, retry_after or 0)
            state.update({
                "check_status": "unavailable",
                "checked_at": now,
                "next_check_at": now + retry_delay,
                "failures": failures,
            })
            LOGGER.warning("Vérification GitHub des versions en échec; nouvelle tentative différée de %s s (%s)", retry_delay, type(error).__name__)

        client.set(RELEASE_STATE_KEY, json.dumps(state, separators=(",", ":")), ex=RELEASE_CACHE_TTL)
        return state.get("check_status") == "available"
    except Exception:
        LOGGER.exception("Impossible d’enregistrer le résultat du contrôle de version dans Redis")
        return False
    finally:
        if client is not None:
            if lock_acquired:
                try:
                    client.eval(
                        "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
                        1,
                        RELEASE_LOCK_KEY,
                        lock_token,
                    )
                except Exception:
                    # The lock also expires automatically if Redis is briefly unavailable.
                    pass
            if owned_connection:
                try:
                    client.close()
                except Exception:
                    pass
