"""Read-only client for a user's TigerTag / TigerSystem cloud inventory.

TigerSystem's inventory is held in Firestore. This module deliberately only
implements Firebase sign-in and Firestore reads; it contains no write methods.
"""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

import requests


CONFIG_URL = "https://tigertag-cdn.web.app/__/firebase/init.json"
IDENTITY_URL = "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
REFRESH_URL = "https://securetoken.googleapis.com/v1/token"
FIRESTORE_ROOT = "https://firestore.googleapis.com/v1/projects"
LOOKUP_URLS = {
    "brand": "https://api.tigertag.io/api:tigertag/brand/get/all",
    "material": "https://api.tigertag.io/api:tigertag/material/get/all",
}
HTTP_TIMEOUT = (5, 20)
PAGE_SIZE = 200
MAX_INVENTORY_PAGES = 500
TOKEN_REFRESH_SKEW = 90
LOOKUP_CACHE_SECONDS = 24 * 60 * 60
INVENTORY_CACHE_SECONDS = 30
MAX_CACHED_CREDENTIALS = 32


class TigerSystemError(RuntimeError):
    """Safe, user-facing TigerSystem connector error (never contains tokens)."""


_LOCK = threading.RLock()
_CONFIG: dict[str, Any] | None = None
_CONFIG_EXPIRES = 0.0
_TOKENS: dict[str, dict[str, Any]] = {}
_LOOKUPS: dict[str, Any] = {"expires_at": 0.0, "brand": {}, "material": {}}
_INVENTORIES: dict[str, dict[str, Any]] = {}


def _request_error(response: requests.Response, context: str) -> TigerSystemError:
    if 300 <= response.status_code < 400:
        return TigerSystemError(f"TigerSystem a redirigé la requête de {context}; la redirection a été refusée.")
    error_code = ""
    try:
        error_code = str(response.json().get("error", {}).get("message", ""))
    except (ValueError, AttributeError):
        pass
    if error_code in {"INVALID_PASSWORD", "EMAIL_NOT_FOUND", "INVALID_LOGIN_CREDENTIALS", "USER_DISABLED"}:
        return TigerSystemError("Connexion TigerSystem refusée. Vérifiez l’adresse e-mail et le mot de passe.")
    if error_code == "TOO_MANY_ATTEMPTS_TRY_LATER":
        return TigerSystemError("TigerSystem a temporairement limité les connexions. Réessayez plus tard.")
    if response.status_code == 403 and context == "inventory":
        return TigerSystemError("TigerSystem refuse l’accès à cet inventaire. Vérifiez le compte et ses droits de lecture.")
    if response.status_code == 429:
        return TigerSystemError("TigerSystem limite temporairement les requêtes. Réessayez dans quelques instants.")
    if response.status_code >= 500:
        return TigerSystemError("Un service TigerSystem est temporairement indisponible.")
    return TigerSystemError(f"TigerSystem a refusé la requête de {context} (HTTP {response.status_code}).")


def _request_json(method: str, url: str, *, context: str, **kwargs: Any) -> dict[str, Any]:
    try:
        response = requests.request(method, url, timeout=HTTP_TIMEOUT, allow_redirects=False, **kwargs)
    except requests.RequestException as exc:
        raise TigerSystemError("TigerSystem est injoignable. Vérifiez l’accès Internet du container.") from exc
    if 300 <= response.status_code < 400 or not response.ok:
        raise _request_error(response, context)
    try:
        data = response.json()
    except ValueError as exc:
        raise TigerSystemError(f"TigerSystem a renvoyé une réponse illisible pour {context}.") from exc
    if not isinstance(data, dict):
        raise TigerSystemError(f"La réponse TigerSystem pour {context} est invalide.")
    return data


def _firebase_config() -> dict[str, Any]:
    global _CONFIG, _CONFIG_EXPIRES
    now = time.time()
    with _LOCK:
        if _CONFIG and _CONFIG_EXPIRES > now:
            return _CONFIG
    config = _request_json("GET", CONFIG_URL, context="la configuration publique")
    if not str(config.get("apiKey", "")).strip() or not str(config.get("projectId", "")).strip():
        raise TigerSystemError("La configuration Firebase publique de TigerSystem est incomplète.")
    with _LOCK:
        _CONFIG = config
        _CONFIG_EXPIRES = now + LOOKUP_CACHE_SECONDS
    return config


def _credential_key(email: str, password: str) -> str:
    return hashlib.sha256((email.strip().casefold() + "\0" + password).encode("utf-8")).hexdigest()


def _prune_credential_caches(now: float) -> None:
    for key, token in list(_TOKENS.items()):
        if float(token.get("expires_at", 0)) <= now:
            _TOKENS.pop(key, None)
    for key, inventory in list(_INVENTORIES.items()):
        if float(inventory.get("expires_at", 0)) <= now:
            _INVENTORIES.pop(key, None)
    while len(_TOKENS) > MAX_CACHED_CREDENTIALS:
        _TOKENS.pop(next(iter(_TOKENS)))
    while len(_INVENTORIES) > MAX_CACHED_CREDENTIALS:
        _INVENTORIES.pop(next(iter(_INVENTORIES)))


def clear_cache() -> None:
    """Drop all cached TigerSystem credentials and inventory snapshots."""
    with _LOCK:
        _TOKENS.clear()
        _INVENTORIES.clear()


def clear_cached_credentials(email: str, password: str) -> None:
    """Remove one credential pair's tokens and inventory from memory."""
    key = _credential_key(email, password)
    with _LOCK:
        _TOKENS.pop(key, None)
        _INVENTORIES.pop(key, None)


def _sign_in(email: str, password: str, config: dict[str, Any]) -> dict[str, Any]:
    data = _request_json("POST", IDENTITY_URL, context="la connexion", params={"key": config["apiKey"]},
                         json={"email": email, "password": password, "returnSecureToken": True})
    try:
        expires_in = max(60, int(data.get("expiresIn", 3600)))
        token = {"uid": str(data["localId"]), "id_token": str(data["idToken"]),
                 "refresh_token": str(data["refreshToken"]), "expires_at": time.time() + expires_in}
    except (KeyError, TypeError, ValueError) as exc:
        raise TigerSystemError("La réponse d’authentification TigerSystem est incomplète.") from exc
    return token


def _refresh_token(token: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    data = _request_json("POST", REFRESH_URL, context="le renouvellement de session",
                         params={"key": config["apiKey"]},
                         data={"grant_type": "refresh_token", "refresh_token": token["refresh_token"]})
    try:
        return {"uid": token["uid"], "id_token": str(data["id_token"]),
                "refresh_token": str(data.get("refresh_token") or token["refresh_token"]),
                "expires_at": time.time() + max(60, int(data.get("expires_in", 3600)))}
    except (KeyError, TypeError, ValueError) as exc:
        raise TigerSystemError("Impossible de renouveler la session TigerSystem.") from exc


def _session(email: str, password: str, *, force_refresh: bool = False) -> tuple[dict[str, Any], str]:
    config = _firebase_config()
    key = _credential_key(email, password)
    with _LOCK:
        _prune_credential_caches(time.time())
        token = _TOKENS.get(key)
        now = time.time()
        if token and not force_refresh and token["expires_at"] > now + TOKEN_REFRESH_SKEW:
            _TOKENS.pop(key, None)
            _TOKENS[key] = token
            return token, str(config["projectId"])
        cached_token = token
    # Do not hold the shared cache mutex during Firebase network I/O.
    if cached_token and cached_token.get("refresh_token"):
        try:
            token = _refresh_token(cached_token, config)
        except TigerSystemError:
            token = _sign_in(email, password, config)
    else:
        token = _sign_in(email, password, config)
    with _LOCK:
        _prune_credential_caches(time.time())
        _TOKENS.pop(key, None)
        _TOKENS[key] = token
        _prune_credential_caches(time.time())
    return token, str(config["projectId"])


def _decode_value(value: Any) -> Any:
    if not isinstance(value, dict):
        return None
    if "stringValue" in value:
        return value["stringValue"]
    if "booleanValue" in value:
        return bool(value["booleanValue"])
    if "integerValue" in value:
        try:
            return int(value["integerValue"])
        except (TypeError, ValueError):
            return None
    if "doubleValue" in value:
        try:
            return float(value["doubleValue"])
        except (TypeError, ValueError):
            return None
    if "timestampValue" in value:
        return value["timestampValue"]
    if "nullValue" in value:
        return None
    if "arrayValue" in value:
        return [_decode_value(item) for item in value["arrayValue"].get("values", [])]
    if "mapValue" in value:
        return {key: _decode_value(item) for key, item in value["mapValue"].get("fields", {}).items()}
    if "referenceValue" in value:
        return value["referenceValue"]
    return None


def _decode_document(document: dict[str, Any]) -> dict[str, Any]:
    name = str(document.get("name", ""))
    return {**{key: _decode_value(value) for key, value in document.get("fields", {}).items()},
            "_id": name.rsplit("/", 1)[-1] if name else ""}


def _firestore_collection(token: dict[str, Any], project_id: str, collection: str) -> list[dict[str, Any]]:
    url = f"{FIRESTORE_ROOT}/{project_id}/databases/(default)/documents/users/{token['uid']}/{collection}"
    documents: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(MAX_INVENTORY_PAGES):
        params: dict[str, Any] = {"pageSize": PAGE_SIZE}
        if page_token:
            params["pageToken"] = page_token
        try:
            response = requests.get(url, params=params,
                                    headers={"Authorization": f"Bearer {token['id_token']}"}, timeout=HTTP_TIMEOUT,
                                    allow_redirects=False)
        except requests.RequestException as exc:
            raise TigerSystemError("TigerSystem est injoignable. Vérifiez l’accès Internet du container.") from exc
        if response.status_code == 401:
            raise TigerSystemError("La session TigerSystem a expiré; reconnectez le compte dans les paramètres.")
        if 300 <= response.status_code < 400 or not response.ok:
            raise _request_error(response, "inventory")
        try:
            data = response.json()
        except ValueError as exc:
            raise TigerSystemError("TigerSystem a renvoyé une réponse d’inventaire illisible.") from exc
        documents.extend(_decode_document(item) for item in data.get("documents", []))
        page_token = str(data.get("nextPageToken") or "")
        if not page_token:
            return documents
    raise TigerSystemError("L’inventaire dépasse la limite de lecture paginée. Réduisez-le ou contactez TigerSystem.")


def _lookup_tables() -> tuple[dict[str, str], dict[str, str]]:
    now = time.time()
    with _LOCK:
        if _LOOKUPS["expires_at"] > now:
            return dict(_LOOKUPS["brand"]), dict(_LOOKUPS["material"])
    tables: dict[str, dict[str, str]] = {"brand": {}, "material": {}}
    for kind, url in LOOKUP_URLS.items():
        try:
            response = requests.get(url, timeout=HTTP_TIMEOUT, allow_redirects=False)
            if 300 <= response.status_code < 400 or not response.ok:
                continue
            data = response.json()
            if isinstance(data, list):
                for row in data:
                    if not isinstance(row, dict):
                        continue
                    label = row.get("name") or row.get("label")
                    if label is not None and row.get("id") is not None:
                        tables[kind][str(row["id"])] = str(label)
        except (requests.RequestException, ValueError):
            continue
    with _LOCK:
        for kind in tables:
            if not tables[kind] and _LOOKUPS.get(kind):
                tables[kind] = dict(_LOOKUPS[kind])
        _LOOKUPS.update(tables)
        _LOOKUPS["expires_at"] = now + LOOKUP_CACHE_SECONDS
    return dict(_LOOKUPS["brand"]), dict(_LOOKUPS["material"])


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if result >= 0 and result < 1_000_000_000 else default


def _normalized(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _location(data: dict[str, Any], racks: dict[str, str]) -> str:
    direct = str(data.get("location") or data.get("storage_location") or "").strip()
    if direct:
        return direct[:120]
    rack_value = data.get("rack")
    rack = rack_value if isinstance(rack_value, dict) else {}
    rack_id = str(rack.get("id") or rack.get("rack_id") or data.get("rack_id") or data.get("rackId") or "")
    rack_id = rack_id.rsplit("/", 1)[-1]
    rack_name = str(rack.get("name") or rack.get("label") or data.get("rack_name") or racks.get(rack_id) or rack_id)
    level = rack.get("level", data.get("level", data.get("rack_level")))
    position = rack.get("position", data.get("position", data.get("rack_position")))
    slot = ""
    try:
        if level is not None:
            slot += chr(65 + max(0, min(25, int(level))))
        if position is not None:
            slot += str(int(position) + 1)
    except (TypeError, ValueError, OverflowError):
        slot = ""
    mapped = " · ".join(part for part in (rack_name, slot) if part)
    if mapped:
        return mapped
    # A few older/alternate clients store a printable location directly.
    if isinstance(rack_value, str) and rack_value.strip():
        return rack_value.rsplit("/", 1)[-1][:120]
    return ""


def _product_price(spool: dict[str, Any], products: list[dict[str, Any]], brand: str, material: str) -> float | None:
    """Return an optional TigerSystem product price only for an unambiguous exact match.

    TigerSystem stores buyPriceHt on product records, not on each physical spool.
    This is therefore a product-level estimate, not the spool's purchase history.
    """
    exact_candidates: list[float] = []
    sku_candidates: list[float] = []
    descriptive_candidates: list[float] = []
    product_id = str(spool.get("id_product") or "").strip()
    sku = _normalized(spool.get("sku") or spool.get("barcode"))
    color = _normalized(spool.get("name") or spool.get("color_name"))
    series = _normalized(spool.get("series"))
    target_brand, target_material = _normalized(brand), _normalized(material)

    for product in products:
        price = product.get("buyPriceHt")
        if price is None:
            continue
        try:
            price_value = float(str(price).replace(",", "."))
        except (TypeError, ValueError):
            continue
        if not 0 <= price_value < 1_000_000_000:
            continue

        product_key = str(product.get("key") or "").strip()
        label = product.get("label") if isinstance(product.get("label"), dict) else {}
        seed = product.get("cloudSeed") if isinstance(product.get("cloudSeed"), dict) else {}
        if product_id and (product_key == f"tt:{product_id}" or str(product.get("id_product") or "") == product_id):
            exact_candidates.append(price_value)
            continue

        product_sku = _normalized(product.get("sku") or product.get("ean") or label.get("sku") or seed.get("sku"))
        if sku and product_sku and sku == product_sku:
            sku_candidates.append(price_value)
            continue

        product_brand = _normalized(label.get("brand") or seed.get("brand"))
        product_material = _normalized(label.get("material") or seed.get("material"))
        product_color = _normalized(label.get("colorName") or label.get("color_name") or seed.get("colorName") or seed.get("color_name"))
        product_series = _normalized(label.get("series") or seed.get("series"))
        if not (target_brand and target_material and color and product_brand == target_brand
                and product_material == target_material and product_color == color):
            continue
        if series and product_series and series != product_series:
            continue
        descriptive_candidates.append(price_value)

    # Prefer the strongest available identity. Conflicting weaker matches
    # cannot invalidate an unambiguous exact product or SKU match.
    for candidates in (exact_candidates, sku_candidates, descriptive_candidates):
        if candidates:
            prices = set(candidates)
            return next(iter(prices)) if len(prices) == 1 else None
    return None


def _inventory_rows(spools: list[dict[str, Any]], racks: dict[str, str], products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    brands, materials = _lookup_tables()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for data in spools:
        if data.get("deleted"):
            continue
        spool_id = str(data.get("_id") or data.get("uid") or "").strip()
        if not spool_id:
            continue
        twin = str(data.get("twin_tag_uid") or "").strip()
        physical_key = "|".join(sorted((spool_id, twin))) if twin else spool_id
        if physical_key in seen:
            continue
        seen.add(physical_key)
        remaining = _number(data.get("weight_available"))
        initial = _number(data.get("measure_gr", data.get("measure", data.get("capacity"))), remaining)
        brand_id = str(data.get("id_brand", ""))
        material_id = str(data.get("id_material", ""))
        brand = brands.get(brand_id, str(data.get("brand") or (f"TigerTag #{brand_id}" if brand_id else "TigerTag")))
        material = materials.get(material_id, str(data.get("material") or (f"Matière #{material_id}" if material_id else "Filament")))
        product_price = _product_price(data, products, brand, material)
        updated = data.get("updated_at")
        if isinstance(updated, dict) and updated.get("seconds") is not None:
            try:
                received_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(updated["seconds"])))
            except (TypeError, ValueError, OverflowError, OSError):
                received_at = ""
        else:
            received_at = ""
        rows.append({
            "id": spool_id,
            "brand": brand,
            "material": material,
            "color": str(data.get("name") or data.get("color_name") or ""),
            "product_key": str(data.get("series") or ""),
            "sku": str(data.get("sku") or data.get("barcode") or ""),
            "initial_weight_g": initial,
            "remaining_weight_g": remaining,
            "purchase_cost_eur": product_price,
            "purchase_cost_source": "TigerSystem · prix produit HT" if product_price is not None else "",
            "location": _location(data, racks),
            "lot_code": spool_id,
            "notes": str(data.get("message") or ""),
            "received_at": received_at,
            "created_by": "TigerSystem",
            "low_stock_alert_enabled": False,
            "low_stock_alert_mode": "spool",
            "low_stock_alert_threshold_g": 0,
            "external_source": "tigersystem",
            "external_id": spool_id,
        })
    rows.sort(key=lambda row: (row["material"].casefold(), row["brand"].casefold(),
                               row["color"].casefold(), row["id"].casefold()))
    return rows


def read_inventory(email: str, password: str) -> dict[str, Any]:
    email = str(email or "").strip()
    password = str(password or "")
    if not email or not password:
        raise TigerSystemError("Renseignez l’adresse e-mail et le mot de passe du compte TigerSystem.")
    key = _credential_key(email, password)
    now = time.time()
    with _LOCK:
        _prune_credential_caches(now)
        cached = _INVENTORIES.get(key)
        if cached and cached["expires_at"] > now:
            _INVENTORIES.pop(key, None)
            _INVENTORIES[key] = cached
            return {"filaments": [dict(row) for row in cached["filaments"]], "count": cached["count"]}
    token, project_id = _session(email, password)
    try:
        spools = _firestore_collection(token, project_id, "inventory")
    except TigerSystemError as exc:
        if "session TigerSystem a expiré" not in str(exc):
            raise
        token, project_id = _session(email, password, force_refresh=True)
        spools = _firestore_collection(token, project_id, "inventory")
    try:
        rack_docs = _firestore_collection(token, project_id, "racks")
    except TigerSystemError:
        rack_docs = []
    try:
        product_docs = _firestore_collection(token, project_id, "products")
    except TigerSystemError:
        product_docs = []
    racks = {str(item.get("_id")): str(item.get("name") or item.get("label") or item.get("_id")) for item in rack_docs}
    rows = _inventory_rows(spools, racks, product_docs)
    with _LOCK:
        _prune_credential_caches(time.time())
        _INVENTORIES.pop(key, None)
        _INVENTORIES[key] = {"filaments": rows, "count": len(rows), "expires_at": now + INVENTORY_CACHE_SECONDS}
        _prune_credential_caches(time.time())
    return {"filaments": [dict(row) for row in rows], "count": len(rows)}
