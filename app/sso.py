"""OpenID Connect client helpers for trusted identity providers such as Synology SSO."""

from __future__ import annotations

import re
from typing import Any

from authlib.integrations.starlette_client import OAuth


def oidc_client(settings: dict[str, Any], client_secret: str):
    oauth = OAuth()
    oauth.register(
        name="oidc",
        client_id=str(settings.get("oidc_client_id") or ""),
        client_secret=client_secret,
        server_metadata_url=str(settings.get("oidc_well_known_url") or ""),
        client_kwargs={"scope": str(settings.get("oidc_scope") or "openid profile email groups")},
    )
    return oauth.oidc


def oidc_identity(claims: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
    username = str(claims.get("preferred_username") or claims.get("email") or claims.get("sub") or "").strip()
    if not username or len(username) > 120 or any(ord(char) < 32 for char in username):
        return None
    groups_claim = str(settings.get("oidc_groups_claim") or "groups")
    raw_groups = claims.get(groups_claim, [])
    if isinstance(raw_groups, str):
        raw_groups = re.split(r"[,;]", raw_groups)
    if not isinstance(raw_groups, (list, tuple, set)):
        return None
    groups = {str(value).strip().casefold() for value in raw_groups if str(value).strip()}
    mapping = {
        "admin": str(settings.get("oidc_admin_group") or "Admin").strip().casefold(),
        "quotes": str(settings.get("oidc_quotes_group") or "Devis").strip().casefold(),
        "billing": str(settings.get("oidc_billing_group") or "Facturation").strip().casefold(),
        "stock": str(settings.get("oidc_stock_group") or "GestionStock").strip().casefold(),
        "budget": str(settings.get("oidc_budget_group") or "Budget").strip().casefold(),
    }
    roles = [role for role, group in mapping.items() if group and group in groups]
    if not roles:
        return None
    display_name = str(claims.get("name") or username).strip()[:120]
    return {"username": username, "display_name": display_name or username, "roles": roles,
            "provider": "oidc", "must_change_password": False}
