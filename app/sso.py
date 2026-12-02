"""OpenID Connect client helpers for trusted identity providers."""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from authlib.integrations.starlette_client import OAuth


OIDC_CONTROL_CLAIMS = {
    "iss", "sub", "aud", "exp", "iat", "nbf", "auth_time", "nonce", "at_hash",
    "c_hash", "acr", "amr", "azp", "sid", "jti", "access_token", "refresh_token",
    "id_token", "token_type", "expires_in", "scope", "client_id", "client_secret",
    "code", "state", "response_type", "grant_type",
}
SENSITIVE_CLAIM_KEY_PARTS = ("token", "secret", "password", "credential", "authorization", "apikey", "api_key")
MAX_PROFILE_CLAIMS = 64
MAX_PROFILE_ITEMS = 32
MAX_PROFILE_DEPTH = 3
MAX_PROFILE_VALUE_LENGTH = 500


def oidc_client(settings: dict[str, Any], client_secret: str):
    oauth = OAuth()
    oauth.register(
        name="oidc",
        client_id=str(settings.get("oidc_client_id") or ""),
        client_secret=client_secret,
        server_metadata_url=str(settings.get("oidc_well_known_url") or ""),
        client_kwargs={"scope": str(settings.get("oidc_scope") or "openid email groups")},
    )
    return oauth.oidc


def _clean_fqdn(value: Any) -> str:
    return str(value or "").strip().rstrip(".").casefold()


def normalize_oidc_fqdn(value: Any) -> str:
    fqdn = _clean_fqdn(value)
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    try:
        ipaddress.ip_address(fqdn)
        is_ip_address = True
    except ValueError:
        is_ip_address = False
    if not fqdn or is_ip_address or len(fqdn) > 253 or not re.fullmatch(rf"{label}(?:\.{label})+", fqdn):
        raise ValueError("Saisissez le FQDN du répertoire utilisé par les claims OIDC, par exemple ldap.example.org.")
    return fqdn


def strip_oidc_fqdn(value: Any, fqdn: str, *, preserve_email: bool = False) -> str:
    """Remove only the configured LDAP suffix; leave unrelated email domains alone."""
    result = str(value or "").strip()
    normalized_fqdn = _clean_fqdn(fqdn)
    if not result or not normalized_fqdn or (preserve_email and "@" in result):
        return result
    suffix = f"@{normalized_fqdn}"
    if result.casefold().endswith(suffix):
        return result[:-len(suffix)].rstrip()
    return result


def _clean_claim_value(value: Any, fqdn: str, key: str = "", depth: int = 0) -> Any:
    if depth > MAX_PROFILE_DEPTH:
        return None
    if isinstance(value, str):
        return strip_oidc_fqdn(value[:MAX_PROFILE_VALUE_LENGTH], fqdn, preserve_email=key.casefold() == "email")
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (list, tuple, set)):
        return [cleaned for item in list(value)[:MAX_PROFILE_ITEMS]
                if (cleaned := _clean_claim_value(item, fqdn, key, depth + 1)) is not None]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for raw_key, raw_value in list(value.items())[:MAX_PROFILE_ITEMS]:
            claim_key = str(raw_key).strip()[:80]
            if not claim_key or any(ord(char) < 32 for char in claim_key):
                continue
            child = _clean_claim_value(raw_value, fqdn, claim_key, depth + 1)
            if child is not None:
                cleaned[claim_key] = child
        return cleaned
    return None


def _claim_strings(value: Any, fqdn: str) -> list[str]:
    if isinstance(value, str):
        values = re.split(r"[,;\r\n]", value)
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        return []
    result: list[str] = []
    for item in values[:MAX_PROFILE_ITEMS]:
        if not isinstance(item, str):
            continue
        group = strip_oidc_fqdn(item, fqdn)
        if group and len(group) <= MAX_PROFILE_VALUE_LENGTH and not any(ord(char) < 32 for char in group):
            result.append(group)
    return result


def _is_profile_claim(key: str, groups_claim: str) -> bool:
    normalized_key = key.casefold()
    if not key or normalized_key in OIDC_CONTROL_CLAIMS or normalized_key == groups_claim.casefold():
        return False
    return not any(part in normalized_key for part in SENSITIVE_CLAIM_KEY_PARTS)


def oidc_identity(claims: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
    fqdn = _clean_fqdn(settings.get("oidc_fqdn"))
    username_value = claims.get("preferred_username") or claims.get("username")
    if username_value:
        username = strip_oidc_fqdn(username_value, fqdn)
    else:
        username = strip_oidc_fqdn(claims.get("email") or claims.get("sub"), fqdn, preserve_email=True)
    if not username or len(username) > 120 or any(ord(char) < 32 for char in username):
        return None

    groups_claim = str(settings.get("oidc_groups_claim") or "groups").strip()
    group_values = _claim_strings(claims.get(groups_claim, []), fqdn)
    groups = {value.casefold() for value in group_values}
    mapping = {
        "admin": str(settings.get("oidc_admin_group") or "Admin").strip(),
        "quotes": str(settings.get("oidc_quotes_group") or "Devis").strip(),
        "billing": str(settings.get("oidc_billing_group") or "Facturation").strip(),
        "stock": str(settings.get("oidc_stock_group") or "GestionStock").strip(),
        "budget": str(settings.get("oidc_budget_group") or "Budget").strip(),
    }
    normalized_mapping = {role: strip_oidc_fqdn(group, fqdn).casefold() for role, group in mapping.items()}
    roles = [role for role, group in normalized_mapping.items() if group and group in groups]
    if not roles:
        return None

    name = strip_oidc_fqdn(claims.get("name"), fqdn)
    if not name:
        name_parts = [strip_oidc_fqdn(claims.get(key), fqdn) for key in ("given_name", "family_name")]
        name = " ".join(part for part in name_parts if part)
    if not name:
        name = strip_oidc_fqdn(claims.get("displayName") or claims.get("cn"), fqdn, preserve_email=True)
    display_name = (name or username).strip()[:120]

    profile: dict[str, Any] = {}
    for raw_key, raw_value in list(claims.items())[:MAX_PROFILE_CLAIMS]:
        key = str(raw_key).strip()[:80]
        if not _is_profile_claim(key, groups_claim):
            continue
        if any(ord(char) < 32 for char in key):
            continue
        cleaned = _clean_claim_value(raw_value, fqdn, key)
        if cleaned is not None:
            profile[key] = cleaned
    # This application only displays the groups that grant RADIS roles.
    profile["groups"] = [strip_oidc_fqdn(mapping[role], fqdn) for role in roles]

    return {"username": username, "display_name": display_name, "roles": roles,
            "provider": "oidc", "must_change_password": False,
            "profile_claims": profile}
