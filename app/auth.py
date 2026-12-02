"""Authentication primitives shared by routes and middleware."""

from __future__ import annotations

import hashlib
import ipaddress
import re
import secrets
from datetime import timedelta
from typing import Any

from psycopg.types.json import Jsonb
from starlette.requests import Request

from .database import connect_database, current_connection
from .passwords import hash_password, password_needs_rehash, verify_password

SESSION_TTL = timedelta(hours=12)
USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
ROLE_VALUES = {"admin", "quotes", "billing", "stock", "budget"}
ROLE_ORDER = ("admin", "quotes", "billing", "stock", "budget")


def normalize_username(value: Any) -> str:
    username = str(value or "").strip().lower()
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("Le nom d’utilisateur doit contenir 1 à 64 lettres, chiffres, points, tirets ou soulignés.")
    return username


def normalize_roles(value: Any) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > len(ROLE_VALUES):
        raise ValueError("Sélectionnez au moins un groupe valide.")
    selected = set(value)
    if len(selected) != len(value) or not selected.issubset(ROLE_VALUES):
        raise ValueError("Les groupes sélectionnés sont invalides.")
    return [role for role in ROLE_ORDER if role in selected]


def authenticate_and_create_session(username: str, password: str, provider: str = "local",
                                    remote_ip: str = "", country_code: str = "",
                                    fallback_allowed: bool = False) -> tuple[dict[str, Any], str, str] | None:
    """Verify a local password and insert its session in one locked transaction."""
    try:
        normalized = normalize_username(username)
    except ValueError:
        normalized = ""
    session_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    with connect_database() as connection:
        app_settings_row = connection.execute(
            "SELECT payload->'app_settings' FROM radis_app_state WHERE id=1 FOR SHARE"
        ).fetchone()
        app_settings = dict(app_settings_row[0] or {}) if app_settings_row else {}
        auth_provider = str(app_settings.get("auth_provider") or "local")
        if auth_provider != "local" and not fallback_allowed:
            return None
        row = connection.execute(
            """SELECT username, display_name, password_hash, roles, enabled, must_change_password
               FROM radis_users WHERE username=%s FOR UPDATE""",
            (normalized,),
        ).fetchone()
        stored_hash = row[2] if row else None
        valid = verify_password(stored_hash, password)
        if not row or not row[4] or not valid:
            return None
        user_roles = list(row[3])
        if auth_provider != "local" and "admin" not in user_roles:
            return None
        if "admin" in user_roles and app_settings.get("local_admin_ip_restriction_enabled"):
            allowed_cidrs = app_settings.get("local_admin_allowed_cidrs") or []
            try:
                address = ipaddress.ip_address(remote_ip)
                if not allowed_cidrs or not any(address in ipaddress.ip_network(cidr, strict=False) for cidr in allowed_cidrs):
                    return None
            except (ValueError, TypeError):
                return None
        if password_needs_rehash(stored_hash):
            updated_hash = hash_password(password)
            connection.execute(
                "UPDATE radis_users SET password_hash=%s,updated_at=now() WHERE username=%s",
                (updated_hash, normalized),
            )
        connection.execute("DELETE FROM radis_sessions WHERE expires_at <= now()")
        connection.execute(
            """INSERT INTO radis_sessions(token_hash,username,csrf_hash,expires_at)
               VALUES (%s,%s,%s,now()+%s)""",
            (_digest(session_token), normalized, _digest(csrf_token), SESSION_TTL),
        )
        connection.execute(
            """INSERT INTO radis_login_activity(username,provider,last_login_at,last_ip,country_code)
               VALUES (%s,'local',now(),%s,%s)
               ON CONFLICT (username) DO UPDATE SET provider='local',last_login_at=now(),last_ip=EXCLUDED.last_ip,country_code=EXCLUDED.country_code""",
            (normalized, remote_ip[:80], country_code[:2].upper()),
        )
    user = {"username": row[0], "display_name": row[1], "roles": user_roles,
            "provider": "local", "must_change_password": bool(row[5])}
    return user, session_token, csrf_token


def current_auth_context(session_token: str | None) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
    """Read the auth configuration and local session in a single database round trip."""
    with connect_database() as connection:
        row = connection.execute(
            """SELECT app.payload->'app_settings', u.username, u.display_name, u.roles,
                      u.enabled, u.must_change_password, s.csrf_hash
               FROM radis_app_state app
               LEFT JOIN radis_sessions s ON s.token_hash=%s AND s.expires_at > now()
               LEFT JOIN radis_users u ON u.username=s.username
               WHERE app.id=1""",
            (_digest(session_token) if session_token else None,),
        ).fetchone()
    if not row:
        return {}, None, None
    settings = row[0] or {}
    if not row[1] or not row[4]:
        return settings, None, None
    user = {"username": row[1], "display_name": row[2], "roles": list(row[3]),
            "provider": "local", "must_change_password": bool(row[5])}
    return settings, user, row[6]


def revoke_session(session_token: str | None) -> None:
    if not session_token:
        return
    with connect_database() as connection:
        connection.execute("DELETE FROM radis_sessions WHERE token_hash=%s", (_digest(session_token),))


def authentik_user(request: Request, settings: dict[str, Any], client_ip: str | None = None) -> dict[str, Any] | None:
    client_host = request.client.host if request.client else ""
    try:
        client_address = ipaddress.ip_address(client_host)
        trusted = any(client_address in ipaddress.ip_network(value, strict=False)
                      for value in settings.get("authentik_trusted_proxy_cidrs", []))
    except (ValueError, TypeError):
        trusted = False
    if not trusted:
        return None

    username_header = str(settings.get("authentik_username_header", "X-authentik-username"))
    groups_header = str(settings.get("authentik_groups_header", "X-authentik-groups"))
    username = str(request.headers.get(username_header, "")).strip()
    if not username or len(username) > 120 or "\r" in username or "\n" in username:
        return None
    groups = {item.strip().casefold() for item in request.headers.get(groups_header, "").split(",") if item.strip()}
    role_map = {
        "admin": str(settings.get("authentik_admin_group", "Admin")).strip().casefold(),
        "quotes": str(settings.get("authentik_quotes_group", "Devis")).strip().casefold(),
        "billing": str(settings.get("authentik_billing_group", "Facturation")).strip().casefold(),
    }
    role_map["stock"] = str(settings.get("authentik_stock_group", "GestionStock")).strip().casefold()
    role_map["budget"] = str(settings.get("authentik_budget_group", "Budget")).strip().casefold()
    roles = [role for role, group in role_map.items() if group and group in groups]
    if not roles:
        return None
    display_name = str(request.headers.get("X-authentik-name", username)).strip()[:120] or username
    return {"username": username, "display_name": display_name, "roles": roles,
            "provider": "authentik", "must_change_password": False}


def record_external_login(username: str, provider: str, remote_ip: str, country_code: str = "",
                          display_name: str = "", force: bool = False,
                          profile_claims: dict[str, Any] | None = None) -> None:
    """Keep only each identity's latest seen login/activity, not a historical IP log."""
    provider_key = provider[:20].casefold()
    activity_key = f"{provider_key}:{username[:120].casefold()}"
    claims_json = Jsonb(profile_claims) if profile_claims is not None else None
    with connect_database() as connection:
        connection.execute(
            """INSERT INTO radis_login_activity(username,provider,display_name,last_login_at,last_ip,country_code,profile_claims)
               VALUES (%s,%s,%s,now(),%s,%s,COALESCE(%s,'{}'::jsonb))
               ON CONFLICT (username) DO UPDATE SET provider=EXCLUDED.provider,display_name=EXCLUDED.display_name,last_login_at=now(),
                 last_ip=EXCLUDED.last_ip,country_code=EXCLUDED.country_code,
                 profile_claims=CASE WHEN %s::jsonb IS NULL THEN radis_login_activity.profile_claims ELSE EXCLUDED.profile_claims END
               WHERE radis_login_activity.last_login_at < now() - interval '10 minutes' OR %s""",
            (activity_key[:140], provider_key, display_name[:120], remote_ip[:80], country_code[:2].upper(),
             claims_json, claims_json, force),
        )


def external_login_profile(username: str, provider: str = "oidc") -> dict[str, Any]:
    """Return the signed-in external user's own last verified profile claims."""
    provider_key = provider[:20].casefold()
    activity_key = f"{provider_key}:{username[:120].casefold()}"[:140]
    with connect_database() as connection:
        row = connection.execute(
            "SELECT profile_claims FROM radis_login_activity WHERE username=%s AND provider=%s",
            (activity_key, provider_key),
        ).fetchone()
    claims = row[0] if row else {}
    return claims if isinstance(claims, dict) else {}


def local_users() -> list[dict[str, Any]]:
    with connect_database() as connection:
        rows = connection.execute(
            """SELECT u.username, u.display_name, u.roles, u.enabled, u.must_change_password, u.created_at,
                      a.last_login_at, a.last_ip, a.country_code, COALESCE(a.provider,'local')
               FROM radis_users u LEFT JOIN radis_login_activity a ON a.username=u.username AND a.provider='local' ORDER BY u.username"""
        ).fetchall()
    result = [{"username": row[0], "display_name": row[1], "roles": list(row[2]), "enabled": bool(row[3]),
             "must_change_password": bool(row[4]), "created_at": row[5].isoformat(),
             "last_login_at": row[6].isoformat() if row[6] else None, "last_ip": row[7] or "",
             "country_code": row[8] or "", "provider": row[9], "managed_by_sso": False} for row in rows]
    with connect_database() as connection:
        external_rows = connection.execute(
            """SELECT a.username,a.display_name,a.provider,a.last_login_at,a.last_ip,a.country_code
               FROM radis_login_activity a WHERE a.provider IN ('authentik','oidc') ORDER BY a.username"""
        ).fetchall()
    result.extend({"username": row[0].split(":",1)[1] if ":" in row[0] else row[0], "display_name": row[1] or row[0], "roles": [], "enabled": True,
                   "must_change_password": False, "created_at": None,
                   "last_login_at": row[3].isoformat() if row[3] else None, "last_ip": row[4] or "",
                   "country_code": row[5] or "", "provider": row[2], "managed_by_sso": True}
                  for row in external_rows)
    return result


def audit_event(actor: str, action: str, target: str, details: dict[str, Any] | None = None) -> None:
    connection = current_connection()
    if connection is None:
        raise RuntimeError("Les événements d’audit doivent être enregistrés dans la transaction protégée.")
    from psycopg.types.json import Jsonb

    connection.execute(
        "INSERT INTO radis_audit_log (actor, action, target, details) VALUES (%s, %s, %s, %s)",
        (actor[:120], action[:80], target[:160], Jsonb(details or {})),
    )


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
