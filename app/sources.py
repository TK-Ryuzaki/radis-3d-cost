from __future__ import annotations

import logging
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import math
import os
import random
import re
import socket
import time
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit, urlunsplit

import pdfplumber
import requests
from defusedxml import ElementTree as ET


UA = "RADIS-3D-Cost/0.1 (catalogue and public tariff refresh)"
REGIONS = {"Belgique": 0, "Flandre": 1, "Bruxelles": 2, "Wallonie": 3}
LOGGER = logging.getLogger(__name__)
HTTP_429_MAX_DELAY_SECONDS = 24 * 60 * 60
HTTP_429_MAX_INLINE_WAIT_SECONDS = 60


class CatalogRateLimitedError(ValueError):
    """A supplier asked us to pause requests; the worker should retry later."""

    def __init__(self, message: str, retry_after_seconds: float = 300) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1.0, min(float(retry_after_seconds), HTTP_429_MAX_DELAY_SECONDS))


def _assert_public_https(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("Les sources doivent utiliser une URL HTTPS publique sans identifiants.")
    host = parts.hostname.rstrip(".").lower()
    if parts.port not in (None, 443) or host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal", ".home", ".lan")):
        raise ValueError("La source catalogue doit être hébergée sur un domaine public en HTTPS.")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
        except OSError as exc:
            raise ValueError("Le domaine de la source catalogue ne résout pas vers une adresse publique.") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("La source catalogue ne peut pas cibler une adresse privée ou réservée.")


def validate_catalog_url(url: str) -> str:
    clean = _clean_url(url)
    _assert_public_https(clean)
    return clean


def _safe_get(
    session: requests.Session,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: int = 35,
    max_bytes: int = 50 * 1024 * 1024,
) -> requests.Response:
    current = url
    for _ in range(6):
        _assert_public_https(current)
        response = session.get(current, params=params, timeout=timeout, allow_redirects=False, stream=True)
        if _is_rate_limited_response(response):
            delay = _worker_rate_limit_delay(response)
            host = urlsplit(current).hostname or "source"
            LOGGER.warning("Limitation fournisseur pour %s; délai annoncé ou de secours: %.1f s", host, delay)
            response.close()
            raise CatalogRateLimitedError(
                "Le fournisseur limite temporairement les requêtes; le worker reprendra selon l’échéance affichée.",
                delay,
            )
        params = None
        if response.status_code not in {301, 302, 303, 307, 308} or not response.headers.get("Location"):
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                response.close()
                raise ValueError("La réponse de la source dépasse la limite autorisée.")
            body = bytearray()
            for chunk in response.iter_content(64 * 1024):
                body.extend(chunk)
                if len(body) > max_bytes:
                    response.close()
                    raise ValueError("La réponse de la source dépasse la limite autorisée.")
            response._content = bytes(body)
            response._content_consumed = True
            return response
        response.close()
        current = urljoin(response.url, response.headers["Location"])
    raise ValueError("Trop de redirections lors du chargement du catalogue.")


def _safe_post_json(
    session: requests.Session,
    url: str,
    payload: dict[str, Any],
    *,
    timeout: int = 35,
    max_bytes: int = 8 * 1024 * 1024,
) -> dict[str, Any]:
    """POST bounded JSON only to the validated source host, respecting HTTP 429."""
    _assert_public_https(url)
    response = session.post(
        url, json=payload, timeout=timeout, allow_redirects=False, stream=True,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        if _is_rate_limited_response(response):
            delay = _worker_rate_limit_delay(response)
            host = urlsplit(url).hostname or "source"
            LOGGER.warning("Limitation fournisseur pour %s; délai annoncé ou de secours: %.1f s", host, delay)
            raise CatalogRateLimitedError(
                "Le fournisseur limite temporairement les requêtes; le worker reprendra selon l’échéance affichée.",
                delay,
            )
        if 300 <= response.status_code < 400:
            raise ValueError("L’API JSON redirige la requête; vérifiez l’URL publique de la source.")
        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            raise ValueError("La réponse JSON de la source dépasse la limite autorisée.")
        body = bytearray()
        for chunk in response.iter_content(64 * 1024):
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ValueError("La réponse JSON de la source dépasse la limite autorisée.")
        response._content = bytes(body)
        response._content_consumed = True
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("L’API de la boutique a renvoyé un format JSON inattendu.")
        return result
    except requests.exceptions.JSONDecodeError as exc:
        raise ValueError("L’API de la boutique n’a pas renvoyé de JSON lisible.") from exc
    finally:
        response.close()


def _rate_limit_header(response: requests.Response, *names: str) -> str:
    headers = response.headers
    for name in names:
        value = headers.get(name, "")
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _x_rate_limit_reset_seconds(response: requests.Response) -> float | None:
    """Read X-RateLimit-Reset / RateLimit-Reset as an epoch or delta in seconds."""
    raw_reset = _rate_limit_header(response, "X-RateLimit-Reset", "RateLimit-Reset")
    if not raw_reset:
        return None
    delay: float | None = None
    try:
        reset_value = float(raw_reset)
        if math.isfinite(reset_value):
            if reset_value >= 1_000_000_000_000:  # tolerate millisecond epochs
                reset_value /= 1000
            if reset_value >= 1_000_000_000:  # conventional Unix timestamp
                delay = reset_value - datetime.now(timezone.utc).timestamp()
            elif 0 < reset_value <= HTTP_429_MAX_DELAY_SECONDS:
                delay = reset_value  # some providers expose a relative reset interval
    except ValueError:
        try:
            reset_at = parsedate_to_datetime(raw_reset)
            if reset_at.tzinfo is None:
                reset_at = reset_at.replace(tzinfo=timezone.utc)
            delay = (reset_at - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            try:
                reset_at = datetime.fromisoformat(raw_reset.replace("Z", "+00:00"))
                if reset_at.tzinfo is None:
                    reset_at = reset_at.replace(tzinfo=timezone.utc)
                delay = (reset_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return None
    if delay is None or not math.isfinite(delay) or delay <= 0:
        return None
    return min(delay, HTTP_429_MAX_DELAY_SECONDS)


def _rate_limit_remaining(response: requests.Response) -> float | None:
    raw_remaining = _rate_limit_header(response, "X-RateLimit-Remaining", "RateLimit-Remaining")
    if not raw_remaining:
        return None
    try:
        value = float(raw_remaining)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _is_rate_limited_response(response: requests.Response) -> bool:
    """Recognize 429s and provider 403s that explicitly report an exhausted quota."""
    if response.status_code == 429:
        return True
    remaining = _rate_limit_remaining(response)
    return response.status_code == 403 and remaining is not None and remaining <= 0


def _parse_retry_after(response: requests.Response, attempt: int) -> float:
    raw_delay = _rate_limit_header(response, "Retry-After")
    delays: list[float] = []
    if raw_delay:
        try:
            delay = float(raw_delay)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(raw_delay)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = 300.0 * (2 ** attempt)
        if math.isfinite(delay):
            delays.append(max(1.0, delay))
    reset_delay = _x_rate_limit_reset_seconds(response)
    if reset_delay is not None:
        delays.append(reset_delay)
    if delays:
        return min(max(delays), HTTP_429_MAX_DELAY_SECONDS)
    if raw_delay:
        delay = 300.0 * (2 ** attempt)
    else:
        delay = float(2 ** (attempt + 1))
    if not math.isfinite(delay):
        delay = float(2 ** (attempt + 1))
    return max(1.0, min(delay, HTTP_429_MAX_DELAY_SECONDS))


def _retry_after_seconds(response: requests.Response, attempt: int) -> float | None:
    """Return a short retry interval, or None when an inline retry is too soon."""
    delay = _parse_retry_after(response, attempt)
    if delay > HTTP_429_MAX_INLINE_WAIT_SECONDS:
        return None
    return delay


def _worker_rate_limit_delay(response: requests.Response) -> float:
    """Resolve provider rate-limit headers for the worker without sleeping inline."""
    if not _rate_limit_header(response, "Retry-After") and _x_rate_limit_reset_seconds(response) is None:
        return 300.0
    short_delay = _retry_after_seconds(response, 0)
    return short_delay if short_delay is not None else _parse_retry_after(response, 0)


def catalog_rate_limit_delay(attempts: int, retry_after_seconds: float) -> float:
    """Return exponential worker backoff with additive jitter, never before Retry-After."""
    try:
        attempt = max(1, int(attempts))
    except (TypeError, ValueError):
        attempt = 1
    backoff = min(300 * (2 ** min(attempt - 1, 10)), 6 * 60 * 60)
    jitter_window = min(5 * 60, backoff * 0.2)
    jitter = random.uniform(0.0, jitter_window)
    try:
        provider_delay = max(0.0, float(retry_after_seconds))
    except (TypeError, ValueError):
        provider_delay = 300.0
    return min(max(provider_delay, float(backoff)) + jitter, 24 * 60 * 60)


def parse_currency_rates(xml_content: bytes, source: str) -> dict[str, Any]:
    """Parse bounded ECB XML with entity and DTD processing disabled."""
    root = ET.fromstring(xml_content, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    rates: dict[str, float] = {"EUR": 1.0}
    period = ""
    for element in root.iter():
        if element.tag.endswith("Cube") and element.attrib.get("time"):
            period = element.attrib["time"]
        code, value = element.attrib.get("currency"), element.attrib.get("rate")
        if code and value:
            rate = float(value)
            if rate > 0 and rate < 1_000_000:
                rates[code.upper()] = rate
    if len(rates) < 2:
        raise ValueError("Le flux de référence BCE ne contient aucun taux exploitable.")
    return {"base": "EUR", "rates": rates, "period": period, "source": source,
            "fetched_at": now_iso(), "status": "ok"}


def refresh_currency_rates() -> dict[str, Any]:
    """Fetch official ECB reference rates, expressed as units per EUR."""
    url = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    response = _safe_get(session, url, timeout=20, max_bytes=1024 * 1024)
    response.raise_for_status()
    return parse_currency_rates(response.content, url)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_url(value: str, *, remove_shopify_locale: bool = False) -> str:
    # A backslash copied into a Compose scalar (for example https\\://) is not
    # part of a URL. Shopify's JSON endpoints also reject locale-prefixed paths.
    value = value.strip().replace("\\", "")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"URL source invalide: {value}")
    path = parsed.path
    if remove_shopify_locale:
        path = re.sub(r"^/(?:[a-z]{2}(?:-[a-z]{2})?)(?=/)", "", path, count=1, flags=re.I)
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def normalize_esun_url(value: str) -> str:
    """Move obsolete eSUN EU storefront URLs to the current public catalogue."""
    base = _clean_url(value)
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    if host in {"www.esun3dstoreeu.com", "esun3dstoreeu.com", "eu.esun3dstore.com"}:
        return "https://eu.esun3d.com/filaments"
    if host in {"eu.esun3d.com", "www.esun3d.com", "esun3d.com"} and parts.path in {"", "/"}:
        return "https://eu.esun3d.com/filaments"
    if host in {"www.esun3d.com", "esun3d.com"}:
        return urlunsplit(("https", "eu.esun3d.com", parts.path, parts.query, ""))
    return base


def _weight_g(variant: dict[str, Any], product: dict[str, Any]) -> float | None:
    # Prefer the size sold in the variant label over shipping/package weight.
    # Shopify stores often set the latter 20–40% above net filament weight.
    text = f"{variant.get('title', '')} {variant.get('option1', '')} {variant.get('option2', '')} {variant.get('option3', '')} {product.get('title', '')}"
    match = re.search(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|g)\b", text, re.I)
    if match:
        value = float(match.group(1).replace(",", "."))
        return value * (1000 if match.group(2).lower() == "kg" else 1)
    weight = variant.get("weight")
    unit = str(variant.get("weight_unit") or "g").lower()
    if weight is None and variant.get("grams"):
        return float(variant["grams"])
    if weight:
        return float(weight) * ({"kg": 1000, "g": 1, "lb": 453.592, "oz": 28.3495}.get(unit, 1))
    return None


def _format(product: dict[str, Any], variant: dict[str, Any]) -> str:
    text = " ".join([str(product.get("title", "")), str(variant.get("title", "")), *[str(v) for v in variant.get("options", [])]]).lower()
    if any(word in text for word in ("refill", "recharge")):
        return "Recharge"
    if any(word in text for word in ("spool", "bobine", "with spool")):
        return "Bobine"
    return "Format non précisé"


def _dedupe_catalog_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for record in records:
        key = str(record.get("key") or "")
        if key:
            unique.setdefault(key, record)
    return list(unique.values())


class _ProductLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.handles: set[str] = set()
        self.main_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "main":
            self.main_depth += 1
        if tag != "a" or self.main_depth == 0:
            return
        href = dict(attrs).get("href") or ""
        match = re.search(r"/(?:[a-z]{2}(?:-[a-z]{2})?/)?products/([^/?#]+)", href, re.I)
        if match:
            self.handles.add(match.group(1))

    def handle_endtag(self, tag: str) -> None:
        if tag == "main" and self.main_depth:
            self.main_depth -= 1


class _EsunPageParser(HTMLParser):
    """Collect product links and public product metadata from eSUN's current EU storefront."""
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.product_links: set[str] = set()
        self.meta: dict[str, str] = {}
        self.json_ld: list[str] = []
        self.magento_json: list[str] = []
        self.shopify_json: list[str] = []
        self.variant_labels: dict[str, str] = {}
        self.visible_text: list[str] = []
        self._json_ld_depth = 0
        self._magento_depth = 0
        self._shopify_depth = 0
        self._option_value: str | None = None
        self._option_text: list[str] = []
        self._hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        href = values.get("href") or ""
        if re.search(r"/[a-z0-9-]+-product/?(?:[?#]|$)", href, re.I):
            self.product_links.add(href)
        if tag == "meta":
            key = values.get("property") or values.get("name") or values.get("itemprop") or ""
            if key and values.get("content"):
                self.meta[key.lower()] = str(values["content"])
        if tag == "script" and "ld+json" in (values.get("type") or "").lower():
            self._json_ld_depth += 1
            self.json_ld.append("")
        elif tag == "script" and "text/x-magento-init" in (values.get("type") or "").lower():
            self._magento_depth += 1
            self.magento_json.append("")
        elif tag == "script" and (values.get("id") or "").lower() in {"xcotton_pp_variants", "variant-picker-data", "productjson", "product-json"}:
            self._shopify_depth += 1
            self.shopify_json.append("")
        elif tag == "option" and values.get("value") is not None:
            self._option_value = str(values["value"])
            self._option_text = []
        elif tag in {"script", "style", "noscript"}:
            self._hidden_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._json_ld_depth:
            self._json_ld_depth -= 1
        elif tag == "script" and self._magento_depth:
            self._magento_depth -= 1
        elif tag == "script" and self._shopify_depth:
            self._shopify_depth -= 1
        elif tag == "option" and self._option_value is not None:
            label = " ".join(" ".join(self._option_text).split())
            if label:
                self.variant_labels[self._option_value] = label
            self._option_value = None
            self._option_text = []
        elif tag in {"script", "style", "noscript"} and self._hidden_depth:
            self._hidden_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._json_ld_depth and self.json_ld:
            self.json_ld[-1] += data
        elif self._magento_depth and self.magento_json:
            self.magento_json[-1] += data
        elif self._shopify_depth and self.shopify_json:
            self.shopify_json[-1] += data
        elif self._option_value is not None:
            self._option_text.append(data)
        elif not self._hidden_depth:
            clean = " ".join(data.split())
            if clean:
                self.visible_text.append(clean)


class _ArianeProductParser(HTMLParser):
    """Extract product cards and pagination from ArianePlast's PrestaShop pages."""

    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.products: list[dict[str, str]] = []
        self.page_links: list[str] = []
        self._in_product_list = False
        self._product_list_depth = 0
        self._card: dict[str, Any] | None = None
        self._card_div_depth = 0
        self._title_capture_depth = 0
        self._price_capture_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if tag == "div" and values.get("id") == "js-product-list":
            self._in_product_list = True
            self._product_list_depth = 1
        elif self._in_product_list and tag == "div":
            self._product_list_depth += 1

        if tag == "a":
            href = values.get("href") or ""
            if re.search(r"[?&]page=\d+", href, re.I):
                self.page_links.append(href)

        starts_card = tag == "div" and "product-miniature" in classes and self._card is None and self._in_product_list
        if starts_card:
            self._card = {"name_parts": [], "price_parts": [], "href": "", "image_alt": "", "id": str(values.get("data-id-product") or ""), "attribute_id": str(values.get("data-id-product-attribute") or "")}
            self._card_div_depth = 1
            self._title_capture_depth = 0
            self._price_capture_depth = 0
        elif self._card is not None and tag == "div":
            self._card_div_depth += 1

        if self._card is not None:
            href = values.get("href") or ""
            if not self._card["href"] and re.search(r"/\d+(?:-\d+)?-[^/?#]+\.html(?:[#?]|$)", href, re.I):
                self._card["href"] = href
            if tag == "img" and values.get("alt") and not self._card["image_alt"]:
                self._card["image_alt"] = str(values["alt"])
            if "product-title" in classes:
                self._title_capture_depth = 1
            elif self._title_capture_depth and tag not in self.VOID_TAGS:
                self._title_capture_depth += 1
            if values.get("itemprop") == "price":
                content = values.get("content")
                if content:
                    self._card["price"] = str(content)
                else:
                    self._price_capture_depth = 1
            elif self._price_capture_depth and tag not in self.VOID_TAGS:
                self._price_capture_depth += 1
            elif "price" in classes and "regular-price" not in classes and not self._card.get("price"):
                self._price_capture_depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self._title_capture_depth:
            self._title_capture_depth -= 1
        if self._price_capture_depth:
            self._price_capture_depth -= 1
        if self._card is not None and tag == "div":
            self._card_div_depth -= 1
            if self._card_div_depth <= 0:
                self.products.append(self._card)
                self._card = None
                self._title_capture_depth = 0
                self._price_capture_depth = 0
        if self._in_product_list and tag == "div":
            self._product_list_depth -= 1
            if self._product_list_depth <= 0:
                self._in_product_list = False

    def handle_data(self, data: str) -> None:
        if self._card is None:
            return
        if self._title_capture_depth:
            self._card["name_parts"].append(data)
        if self._price_capture_depth:
            self._card["price_parts"].append(data)


class _ColorFabbMagentoParser(HTMLParser):
    """Read Magento product cards and their public configurable-product JSON."""

    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.products: list[dict[str, Any]] = []
        self.page_links: list[str] = []
        self.currency = ""
        self._card: dict[str, Any] | None = None
        self._card_depth = 0
        self._anchor_capture = False
        self._anchor_parts: list[str] = []
        self._script_capture = False
        self._script_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        href = str(values.get("href") or "")
        if tag == "meta":
            key = str(values.get("property") or values.get("name") or "").lower()
            if key in {"product:price:currency", "og:price:currency"} and values.get("content"):
                self.currency = str(values["content"]).upper()
        if tag == "a" and re.search(r"[?&]p=\d+(?:&|$)", href, re.I):
            self.page_links.append(href)

        is_card = tag == "li" and "product-item" in classes and self._card is None
        if is_card:
            self._card = {
                "name_parts": [], "href": "", "image_alt": "", "sku": "", "product_id": "",
                "price_incl": None, "price_excl": None, "config_scripts": [], "text_parts": [],
            }
            self._card_depth = 1
        elif self._card is not None and tag not in self.VOID_TAGS:
            self._card_depth += 1

        if self._card is None:
            return
        if values.get("data-product-sku") and not self._card["sku"]:
            self._card["sku"] = str(values["data-product-sku"])
        if values.get("data-product-id") and not self._card["product_id"]:
            self._card["product_id"] = str(values["data-product-id"])
        if tag == "img" and values.get("alt") and not self._card["image_alt"]:
            self._card["image_alt"] = str(values["alt"])
        if tag == "a" and "product-item-link" in classes:
            self._card["href"] = href
            self._anchor_capture = True
            self._anchor_parts = []
        amount = values.get("data-price-amount")
        if amount is not None:
            label = str(values.get("data-label") or "").casefold()
            class_text = str(values.get("class") or "").casefold()
            if "incl" in label or "including-tax" in class_text:
                self._card["price_incl"] = str(amount)
            elif "excl" in label or "excluding-tax" in class_text:
                self._card["price_excl"] = str(amount)
        if tag == "script" and "text/x-magento-init" in str(values.get("type") or "").lower():
            self._script_capture = True
            self._script_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._script_capture:
            if self._card is not None and self._script_parts:
                self._card["config_scripts"].append("".join(self._script_parts))
            self._script_capture = False
            self._script_parts = []
        if tag == "a" and self._anchor_capture:
            if self._card is not None:
                self._card["name_parts"] = self._anchor_parts[:]
            self._anchor_capture = False
            self._anchor_parts = []
        if self._card is None or tag in self.VOID_TAGS:
            return
        if tag == "li" and self._card_depth == 1:
            name = " ".join(" ".join(self._card["name_parts"]).split())
            self._card["name"] = name or self._card["image_alt"]
            if self._card["name"] and self._card["href"]:
                self.products.append(self._card)
            self._card = None
            self._card_depth = 0
            self._anchor_capture = False
            self._script_capture = False
        else:
            self._card_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._script_capture:
            self._script_parts.append(data)
        if self._anchor_capture:
            self._anchor_parts.append(data)
        if self._card is not None and not self._script_capture:
            self._card["text_parts"].append(data)
        if self._card is not None and not self._script_capture and not self.currency:
            if "€" in data:
                self.currency = "EUR"
            elif "£" in data:
                self.currency = "GBP"
            elif "US$" in data or "USD" in data:
                self.currency = "USD"


def _magento_json_configs(script_contents: list[str]) -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            candidate = value.get("jsonConfig")
            if isinstance(candidate, dict) and isinstance(candidate.get("optionPrices"), dict):
                configs.append(candidate)
            for child in value.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    for script in script_contents:
        try:
            visit(json.loads(script))
        except (json.JSONDecodeError, TypeError):
            continue
    return configs


def _magento_option_values(config: dict[str, Any], variant_id: str) -> dict[str, str]:
    selected = (config.get("index") or {}).get(str(variant_id), {})
    values: dict[str, str] = {}
    if not isinstance(selected, dict):
        return values
    for attribute_id, option_id in selected.items():
        attribute = (config.get("attributes") or {}).get(str(attribute_id), {})
        if not isinstance(attribute, dict):
            continue
        label = str(attribute.get("label") or attribute.get("code") or "")
        for option in attribute.get("options", []):
            if isinstance(option, dict) and str(option.get("id")) == str(option_id):
                values[label] = str(option.get("label") or "")
                break
    return values


def _price_amount(value: Any) -> float | None:
    text = unescape(str(value or "")).replace("\xa0", " ").strip()
    match = re.search(r"\d[\d\s.,]*", text)
    if not match:
        return None
    number = re.sub(r"\s", "", match.group(0))
    if "," in number and "." in number:
        number = number.replace(".", "").replace(",", ".") if number.rfind(",") > number.rfind(".") else number.replace(",", "")
    elif "," in number:
        number = number.replace(",", ".")
    try:
        return float(number)
    except ValueError:
        return None


def _ariane_weight(value: str) -> float | None:
    text = unescape(value).replace("\xa0", " ").replace("_", " ")
    match = re.search(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|g)\b", text, re.I)
    if not match:
        return None
    amount = float(match.group(1).replace(",", "."))
    return round(amount * (1000 if match.group(2).lower() == "kg" else 1), 1)


def _catalog_material(title: str) -> str:
    match = re.search(r"(?<![A-Z0-9])(?:E)?(PET-G|PETG|PCTG|PLA|ABS|ASA|TPU|PVA|PA(?:\d+)?|PC|HIPS|NYLON|PVB|PEEK)(?![A-Z])", title, re.I)
    return match.group(1).upper().replace("PET-G", "PETG") if match else "Filament"


def _catalog_weight_g(text: str) -> float | None:
    weight = _esun_weight(text)
    if weight is not None:
        return weight
    match = re.search(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|grams?|gr|g)\b", text, re.I)
    if not match:
        return None
    amount = float(match.group(1).replace(",", "."))
    return round(amount * (1000 if match.group(2).casefold() == "kg" else 1), 1)


def _catalog_format(text: str) -> str:
    if re.search(r"refil|refill|recharge", text, re.I):
        return "Recharge"
    if re.search(r"sample|échantillon|echantillon", text, re.I):
        return "Échantillon"
    return "Bobine"


PRUSA_CATALOG_QUERY = """query RadisPrusamentCategory($urlSlug: String!, $first: Int!, $afterCursor: String, $currency: String!, $country: String!) {
  category(urlSlug: $urlSlug) {
    id
    name
    products(first: $first, after: $afterCursor) {
      totalCount
      pageInfo { endCursor }
      edges {
        node {
          __typename
          uuid
          slug
          name
          inStock
          availability { name }
          price(priceOptionInput: { currencyCode: $currency, vatCountryCode: $country }) {
            priceWithVat
            priceWithoutVat
          }
          parameters {
            name
            ... on ColorParameter { values { text } }
          }
        }
      }
    }
  }
}"""


def refresh_prusament(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Import Prusa's public GraphQL category pages, including cursor pagination."""
    base = validate_catalog_url(source_url)
    parts = urlsplit(base)
    url_slug = parts.path.lstrip("/")
    if not url_slug.endswith("/"):
        url_slug += "/"
    graphql_url = urlunsplit((parts.scheme, parts.netloc, "/graphql/", "", ""))
    session = requests.Session()
    session.headers.update({
        "User-Agent": UA, "Origin": f"{parts.scheme}://{parts.netloc}",
        "Referer": base, "Accept-Language": "en-BE,en;q=0.8", "Accept": "application/json",
    })
    records: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    cursor: str | None = None
    total_count: int | None = None
    page_size = 100
    max_pages = 30
    for page in range(max_pages):
        payload = _safe_post_json(session, graphql_url, {
            "query": PRUSA_CATALOG_QUERY,
            "variables": {
                "urlSlug": url_slug, "first": page_size, "afterCursor": cursor,
                "currency": "EUR", "country": "BE",
            },
        })
        errors = payload.get("errors")
        if errors:
            message = "; ".join(str(item.get("message") or "GraphQL error") for item in errors if isinstance(item, dict))
            raise ValueError(f"API GraphQL publique Prusa : {message[:400] or 'requête refusée'}.")
        category = (payload.get("data") or {}).get("category") or {}
        connection = category.get("products") or {}
        if total_count is None:
            try:
                total_count = int(connection.get("totalCount") or 0)
            except (TypeError, ValueError):
                total_count = 0
        edges = connection.get("edges") if isinstance(connection.get("edges"), list) else []
        if not edges and not records:
            raise ValueError("La catégorie Prusa répond, mais ne contient pas de références publiques.")
        for edge in edges:
            node = edge.get("node") if isinstance(edge, dict) else None
            if not isinstance(node, dict):
                continue
            title = str(node.get("name") or node.get("defaultName") or "").strip()
            combined = f"{title} {node.get('slug') or ''}"
            if not title or re.search(r"\b(resin|printer|nozzle|accessor(?:y|ies))\b", combined, re.I):
                continue
            if not re.search(r"\b(filament|pla|pet\s*[- ]?g|petg|abs|asa|tpu|pva|nylon|pc|peek|pvb|hips)\b", combined, re.I):
                continue
            weight = _catalog_weight_g(combined)
            price_data = node.get("price") if isinstance(node.get("price"), dict) else {}
            try:
                price = float(str(price_data.get("priceWithVat") or "").replace(",", "."))
            except (TypeError, ValueError):
                continue
            if weight is None or not math.isfinite(price) or price <= 0:
                continue
            product_slug = str(node.get("slug") or "")
            product_url = urljoin(f"{parts.scheme}://{parts.netloc}/", product_slug)
            uuid = str(node.get("uuid") or "")
            parameters = node.get("parameters") if isinstance(node.get("parameters"), list) else []
            color = next((str(value.get("text") or "").strip()
                          for parameter in parameters if isinstance(parameter, dict)
                          and "color" in str(parameter.get("name") or "").casefold()
                          for value in (parameter.get("values") or []) if isinstance(value, dict)
                          and value.get("text")), "Coloris variables")
            available = bool(node.get("inStock"))
            records.append({
                "key": f"{source_id}:{uuid or product_slug}", "source_id": source_id,
                "brand": re.sub(r"\s+(?:EU|Europe|Belgium|Belgique)$", "", source_name, flags=re.I).strip() or "Prusament",
                "material": _catalog_material(title), "product": title, "sku": "", "color": color,
                "format": _catalog_format(title), "weight_g": weight,
                "price_eur": round(price, 2), "compare_at_price_eur": None,
                "available": available, "url": product_url,
                "fetched_at": now_iso(), "source": source_name,
            })
        page_info = connection.get("pageInfo") if isinstance(connection.get("pageInfo"), dict) else {}
        next_cursor = str(page_info.get("endCursor") or "")
        if not next_cursor or next_cursor == cursor or next_cursor in seen_cursors:
            break
        if total_count and len(edges) < page_size:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
        if total_count and len(seen_cursors) * page_size >= total_count:
            break
        if page + 1 >= max_pages:
            raise ValueError(f"Le catalogue Prusa dépasse la limite de sécurité de {max_pages * page_size} références par actualisation.")
        time.sleep(0.25)
    if not records:
        raise ValueError("La catégorie Prusa ne publie aucune référence de filament avec prix et poids exploitables.")
    records = _dedupe_catalog_records(records)
    return {"products": records, "source": base, "fetched_at": now_iso(), "status": "ok",
            "count": len(records), "currency": "EUR"}


ULTIMAKER_CATALOG_QUERY = """query RadisUltiMakerProducts($search: String!, $pageSize: Int!, $currentPage: Int!) {
  products(search: $search, pageSize: $pageSize, currentPage: $currentPage) {
    total_count
    page_info { current_page page_size total_pages }
    items {
      __typename
      name
      sku
      url_key
      stock_status
      categories { name }
      price_range { minimum_price { final_price { value currency } regular_price { value currency } } }
      ... on PhysicalProductInterface { weight }
      ... on ConfigurableProduct {
        variants {
          attributes { label code value_index }
          product {
            __typename name sku url_key stock_status categories { name }
            price_range { minimum_price { final_price { value currency } regular_price { value currency } } }
            ... on PhysicalProductInterface { weight }
          }
        }
      }
    }
  }
}"""


def refresh_ultimaker(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Read UltiMaker/MakerBot's public Magento GraphQL product search."""
    base = validate_catalog_url(source_url)
    parts = urlsplit(base)
    endpoint = urlunsplit((parts.scheme, parts.netloc, "/graphql", "", ""))
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8", "Accept": "application/json"})
    rows: list[dict[str, Any]] = []
    total_pages = 1
    total_count = 0
    for page in range(1, 21):
        payload = _safe_post_json(session, endpoint, {
            "query": ULTIMAKER_CATALOG_QUERY,
            "variables": {"search": "filament", "pageSize": 100, "currentPage": page},
        })
        errors = payload.get("errors")
        if errors:
            message = "; ".join(str(item.get("message") or "GraphQL error") for item in errors if isinstance(item, dict))
            raise ValueError(f"API Magento GraphQL UltiMaker : {message[:400] or 'requête refusée'}.")
        connection = (payload.get("data") or {}).get("products") or {}
        info = connection.get("page_info") if isinstance(connection.get("page_info"), dict) else {}
        try:
            total_count = int(connection.get("total_count") or total_count)
            total_pages = max(1, min(int(info.get("total_pages") or 1), 20))
        except (TypeError, ValueError):
            total_pages = 1
        items = connection.get("items") if isinstance(connection.get("items"), list) else []
        rows.extend(item for item in items if isinstance(item, dict))
        if page >= total_pages or len(items) < 100:
            break
        if page == 20:
            raise ValueError("Le catalogue UltiMaker dépasse la limite de sécurité de 2 000 références par actualisation.")
        time.sleep(0.25)

    records: list[dict[str, Any]] = []
    currencies: set[str] = set()
    material_pattern = re.compile(r"(?<![A-Z0-9])(?:PLA|PET\s*[- ]?G|PETG|PCTG|ABS|ASA|TPU|PVA|PA(?:\d+)?|NYLON|PC|PPS|PEEK|HIPS|PVB)(?![A-Z])", re.I)

    def append_product(parent: dict[str, Any], product: dict[str, Any], attribute_values: list[dict[str, Any]] | None = None) -> None:
        title = str(product.get("name") or parent.get("name") or "").strip()
        categories = product.get("categories") if isinstance(product.get("categories"), list) else parent.get("categories", [])
        category_text = " ".join(str(item.get("name") or "") for item in categories if isinstance(item, dict))
        searchable = f"{title} {category_text}"
        if (not title or not any("material" in str(item.get("name") or "").casefold() for item in categories if isinstance(item, dict))
                or not material_pattern.search(searchable) and "filament" not in title.casefold()
                or re.search(r"\b(filament maker|cleaning|printer|nozzle|accessor(?:y|ies)|\d+\s*[- ]?pack|bundle)\b", title, re.I)):
            return
        weight = _catalog_weight_g(title)
        if weight is None:
            weight = _catalog_weight_g(str(parent.get("name") or ""))
        if weight is None:
            return
        price_range = product.get("price_range") if isinstance(product.get("price_range"), dict) else parent.get("price_range", {})
        minimum = price_range.get("minimum_price") if isinstance(price_range, dict) else {}
        minimum = minimum if isinstance(minimum, dict) else {}
        final = minimum.get("final_price") if isinstance(minimum.get("final_price"), dict) else {}
        regular = minimum.get("regular_price") if isinstance(minimum.get("regular_price"), dict) else {}
        try:
            price = float(final.get("value"))
        except (TypeError, ValueError):
            return
        currency = str(final.get("currency") or regular.get("currency") or "").upper()
        if currency:
            currencies.add(currency)
        if not math.isfinite(price) or price <= 0:
            return
        try:
            compare = float(regular.get("value"))
        except (TypeError, ValueError):
            compare = None
        if compare is None or not math.isfinite(compare) or compare <= price:
            compare = None
        attributes = attribute_values or []
        color = next((str(item.get("label") or "").strip() for item in attributes
                      if isinstance(item, dict) and any(mark in str(item.get("code") or item.get("label") or "").casefold()
                                                         for mark in ("color", "colour", "farbe"))
                      and item.get("label")), "Coloris variables")
        sku = str(product.get("sku") or parent.get("sku") or "").strip()
        url_key = str(product.get("url_key") or parent.get("url_key") or "").strip()
        product_url = urljoin(f"{parts.scheme}://{parts.netloc}/", url_key) if url_key else base
        identity = sku or url_key or title
        records.append({
            "key": f"{source_id}:{identity}", "source_id": source_id,
            "brand": source_name, "material": _catalog_material(searchable), "product": title,
            "sku": sku, "color": color, "format": _catalog_format(searchable), "weight_g": weight,
            "price_eur": round(price, 2), "compare_at_price_eur": round(compare, 2) if compare else None,
            "available": str(product.get("stock_status") or parent.get("stock_status") or "").upper() == "IN_STOCK",
            "url": product_url, "fetched_at": now_iso(), "source": source_name,
        })

    for product in rows:
        variants = product.get("variants") if isinstance(product.get("variants"), list) else []
        if variants:
            for variant in variants:
                if isinstance(variant, dict) and isinstance(variant.get("product"), dict):
                    append_product(product, variant["product"], variant.get("attributes"))
        else:
            append_product(product, product)
    if not records:
        raise ValueError(f"L’API Magento UltiMaker annonce {total_count} produits, mais aucun filament avec poids et prix exploitables n’a été trouvé.")
    if len(currencies) > 1:
        raise ValueError(f"La boutique UltiMaker renvoie plusieurs devises ({', '.join(sorted(currencies))}); utilisez une URL régionale unique.")
    records = _dedupe_catalog_records(records)
    return {"products": records, "source": base, "fetched_at": now_iso(), "status": "ok",
            "count": len(records), "currency": next(iter(currencies), "")}


def _colorfabb_weight(name: str, url: str, option_values: dict[str, str]) -> float | None:
    for label, value in option_values.items():
        if "weight" in label.casefold():
            weight = _catalog_weight_g(value)
            if weight is not None:
                return weight
    return _catalog_weight_g(" ".join([name, url, *option_values.values()]))


def _colorfabb_records_for_card(card: dict[str, Any], source_name: str, source_id: str,
                                currency: str, source_url: str) -> list[dict[str, Any]]:
    name = str(card.get("name") or "").strip()
    product_url = urljoin(source_url, str(card.get("href") or ""))
    configs = _magento_json_configs(card.get("config_scripts") or [])
    records: list[dict[str, Any]] = []
    handled_ids: set[str] = set()
    for config in configs:
        option_prices = config.get("optionPrices") if isinstance(config.get("optionPrices"), dict) else {}
        sku_map = config.get("sku") if isinstance(config.get("sku"), dict) else {}
        salable_ids = {
            str(variant_id)
            for options in (config.get("salable") or {}).values() if isinstance(options, dict)
            for variant_ids in options.values() if isinstance(variant_ids, list)
            for variant_id in variant_ids
        }
        for variant_id, price_info in option_prices.items():
            if not isinstance(price_info, dict):
                continue
            values = _magento_option_values(config, str(variant_id))
            weight = _colorfabb_weight(name, product_url, values)
            final = price_info.get("finalPrice") if isinstance(price_info.get("finalPrice"), dict) else {}
            old = price_info.get("oldPrice") if isinstance(price_info.get("oldPrice"), dict) else {}
            try:
                price = float(final.get("amount"))
            except (TypeError, ValueError):
                continue
            if weight is None or not math.isfinite(price) or price <= 0:
                continue
            try:
                compare = float(old.get("amount"))
            except (TypeError, ValueError):
                compare = None
            if compare is None or not math.isfinite(compare) or compare <= price:
                compare = None
            sku = str(sku_map.get(str(variant_id)) or card.get("sku") or "").strip()
            key = sku or f"{card.get('product_id') or name}-{variant_id}"
            color = next((value for label, value in values.items()
                          if any(mark in label.casefold() for mark in ("color", "colour", "farbe"))), "Coloris variables")
            records.append({
                "key": f"{source_id}:{key}", "source_id": source_id,
                "brand": source_name, "material": _catalog_material(name), "product": name,
                "sku": sku, "color": color, "format": _catalog_format(f"{name} {' '.join(values.values())}"),
                "weight_g": weight, "price_eur": round(price, 2),
                "compare_at_price_eur": round(compare, 2) if compare else None,
                "available": variant_id in salable_ids if salable_ids else True,
                "url": product_url, "fetched_at": now_iso(), "source": source_name,
            })
            handled_ids.add(str(variant_id))
        if handled_ids:
            break
    if records:
        return records
    weight = _colorfabb_weight(name, product_url, {})
    if weight is None:
        # Standard colorFabb filament reels are 750 g; configurable pages override
        # this with Magento's public Spool Weight option where another size exists.
        weight = 750.0
    price = _price_amount(card.get("price_incl") or card.get("price_excl"))
    if price is None or price <= 0:
        return []
    sku = str(card.get("sku") or "").strip()
    key = sku or str(card.get("product_id") or product_url)
    return [{
        "key": f"{source_id}:{key}", "source_id": source_id,
        "brand": source_name, "material": _catalog_material(name), "product": name,
        "sku": sku, "color": "Coloris variables", "format": _catalog_format(name),
        "weight_g": weight, "price_eur": round(price, 2), "compare_at_price_eur": None,
        "available": not bool(re.search(r"\b(out of stock|sold out|unavailable)\b", " ".join(card.get("text_parts") or []), re.I)),
        "url": product_url, "fetched_at": now_iso(), "source": source_name,
    }]


def refresh_colorfabb(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Import ColorFabb Magento catalog cards and all spool sizes without product fan-out."""
    base = validate_catalog_url(source_url)
    parts = urlsplit(base)
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8", "Accept": "text/html,application/xhtml+xml"})
    base_query = parse_qs(parts.query, keep_blank_values=True)
    base_query.pop("p", None)
    page_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(base_query, doseq=True), ""))
    first = _safe_get(session, page_url, timeout=35)
    try:
        first.raise_for_status()
        parser = _ColorFabbMagentoParser()
        parser.feed(first.text)
    finally:
        first.close()
    if not parser.products:
        raise ValueError("La page ColorFabb ne contient pas de liste Magento exploitable; utilisez une catégorie de filaments publique.")
    max_page = 1
    for link in parser.page_links:
        values = parse_qs(urlsplit(urljoin(page_url, link)).query).get("p", [])
        for value in values:
            if str(value).isdigit():
                max_page = max(max_page, int(value))
    if max_page > 50:
        raise ValueError(f"La catégorie ColorFabb annonce {max_page} pages; choisissez une catégorie matière plus précise (limite 50).")
    all_cards = list(parser.products)
    for page in range(2, max_page + 1):
        query = dict(base_query)
        query["p"] = [str(page)]
        current_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), ""))
        response = _safe_get(session, current_url, timeout=35)
        try:
            response.raise_for_status()
            page_parser = _ColorFabbMagentoParser()
            page_parser.feed(response.text)
        finally:
            response.close()
        if not page_parser.products:
            break
        all_cards.extend(page_parser.products)
        time.sleep(0.35)
    currency = parser.currency or "EUR"
    records: list[dict[str, Any]] = []
    for card in all_cards:
        records.extend(_colorfabb_records_for_card(card, source_name, source_id, currency, base))
    records = _dedupe_catalog_records(records)
    if not records:
        raise ValueError("La boutique ColorFabb répond, mais ses produits ne publient aucun prix et poids exploitables.")
    return {"products": records, "source": base, "fetched_at": now_iso(), "status": "ok",
            "count": len(records), "currency": currency}


def refresh_arianeplast(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Read ArianePlast's public PrestaShop manufacturer/category catalogue."""
    base = _clean_url(source_url)
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "fr-BE,fr;q=0.9,en;q=0.8", "Accept": "text/html,application/xhtml+xml"})
    current_url = base
    visited: set[str] = set()
    records: list[dict[str, Any]] = []
    known_urls: set[str] = set()
    for _ in range(50):
        if current_url in visited:
            break
        visited.add(current_url)
        response = _safe_get(session, current_url, timeout=35)
        response.raise_for_status()
        parser = _ArianeProductParser()
        parser.feed(response.text)
        page_records = 0
        for item in parser.products:
            raw_href = str(item.get("href") or "")
            title = " ".join(" ".join(item.get("name_parts") or []).split()) or str(item.get("image_alt") or "").strip()
            if not raw_href or not title:
                continue
            material = _catalog_material(f"{title} {raw_href}")
            if material == "Filament" and not re.search(r"filament|impression 3d", title, re.I):
                continue
            original_weight_source = f"{title} {raw_href}"
            weight = _ariane_weight(original_weight_source)
            price_text = str(item.get("price") or " ".join(item.get("price_parts") or []))
            price = _price_amount(price_text)
            if weight is None or price is None or price <= 0:
                continue
            product_url = urlunsplit((*urlsplit(urljoin(base, raw_href))[:3], "", ""))
            product_sku = str(item.get("id") or urlsplit(product_url).path.rsplit("/", 1)[-1])
            variant_id = str(item.get("attribute_id") or "")
            unique_key = f"{product_sku}-{variant_id or '0'}"
            if unique_key in known_urls:
                continue
            known_urls.add(unique_key)
            page_records += 1
            records.append({"key": f"{source_id}:{product_sku}-{variant_id or '0'}", "source_id": source_id,
                            "brand": re.sub(r"\s+(?:EU|Europe)$", "", source_name, flags=re.I).strip() or "ArianePlast",
                            "material": material, "product": title, "sku": f"{product_sku}-{variant_id or '0'}",
                            "color": title, "format": "Recharge" if re.search(r"recharge|refil", title, re.I) else "Bobine",
                            "weight_g": weight, "price_eur": round(price, 2), "compare_at_price_eur": None,
                            "available": True, "url": product_url, "fetched_at": now_iso(), "source": source_name})
        response.close()
        if page_records == 0:
            break
        current_page = int(parse_qs(urlsplit(current_url).query).get("page", ["1"])[0])
        next_pages = []
        for href in parser.page_links:
            candidate = urljoin(current_url, href)
            for page_num in parse_qs(urlsplit(candidate).query).get("page", []):
                if page_num.isdigit() and int(page_num) > current_page:
                    next_pages.append((int(page_num), candidate))
        if not next_pages:
            break
        current_url = min(next_pages, key=lambda item: item[0])[1]
        time.sleep(0.3)
    records = _dedupe_catalog_records(records)
    if not records:
        raise ValueError("La page ArianePlast répond, mais aucun produit avec prix et poids lisibles n’a été trouvé.")
    return {"products": records, "source": base, "fetched_at": now_iso(), "status": "ok", "count": len(records)}


def _shopify_get(session: requests.Session, url: str, *, params: dict[str, Any] | None = None) -> requests.Response:
    return _safe_get(session, url, params=params, timeout=35)


def _shopify_html_product(product_url: str, html: str) -> dict[str, Any] | None:
    parser = _EsunPageParser()
    parser.feed(html)
    shopify_products: list[dict[str, Any]] = []

    def find_shopify_product(value: Any) -> None:
        if isinstance(value, dict):
            if isinstance(value.get("variants"), list) and value.get("title"):
                shopify_products.append(value)
            for child in value.values():
                if isinstance(child, (dict, list)):
                    find_shopify_product(child)
        elif isinstance(value, list):
            for child in value:
                find_shopify_product(child)

    for script in parser.shopify_json:
        try:
            find_shopify_product(json.loads(script))
        except (json.JSONDecodeError, TypeError):
            continue
    shopify_product = next((item for item in shopify_products if item.get("variants")), None)
    if shopify_product:
        product = dict(shopify_product)
        variants = product.get("variants") or []
        first_price = variants[0].get("price") if variants and isinstance(variants[0], dict) else None
        product["_prices_in_cents"] = isinstance(first_price, int) or isinstance(first_price, float) and first_price >= 1000
        product["url"] = product_url
        return product
    structured = _json_ld_products(parser.json_ld)
    if not structured:
        return None
    product = next((item for item in structured if _json_ld_offers(item)), None)
    if not product:
        return None
    variants = []
    for offer in _json_ld_offers(product):
        if not isinstance(offer, dict) or offer.get("price") is None:
            continue
        variant_url = str(offer.get("url") or "")
        variant_values = parse_qs(urlsplit(variant_url).query).get("variant", [])
        variant_id = variant_values[0] if variant_values else ""
        variants.append({
            "id": variant_id,
            "sku": offer.get("sku") or product.get("sku") or "",
            "title": parser.variant_labels.get(variant_id, ""),
            "price": offer.get("price"),
            "available": str(offer.get("availability") or "").lower().endswith("instock"),
            "weight": None,
            "weight_unit": "g",
        })
    if not variants:
        return None
    return {"id": product.get("productID") or product.get("sku") or product_url,
            "title": product.get("name") or parser.meta.get("og:title", ""),
            "body_html": product.get("description") or "", "variants": variants,
            "url": product_url}


def _products_from_shopify_pages(session: requests.Session, collection_url: str) -> list[dict[str, Any]]:
    """Use Shopify's bulk collection feed when available, then public product pages."""
    parts = urlsplit(collection_url)
    product_match = re.search(r"/products/([^/]+?)(?:\.js)?/?$", parts.path, re.I)
    if product_match:
        handle = product_match.group(1)
        product_path = re.sub(r"/products/[^/]+?(?:\.js)?/?$", f"/products/{handle}.js", parts.path, flags=re.I)
        product_api_url = urlunsplit((parts.scheme, parts.netloc, product_path, "", ""))
        response = _safe_get(session, product_api_url, timeout=25, max_bytes=8 * 1024 * 1024)
        try:
            if response.status_code != 200:
                response.raise_for_status()
                raise ValueError(f"La fiche Shopify répond avec HTTP {response.status_code}.")
            product = response.json()
        except requests.exceptions.JSONDecodeError as exc:
            raise ValueError("La fiche Shopify ne renvoie pas de données produit JSON lisibles.") from exc
        finally:
            response.close()
        if not isinstance(product, dict) or not isinstance(product.get("variants"), list):
            raise ValueError("La fiche Shopify ne contient pas de variantes tarifées exploitables.")
        product["_prices_in_cents"] = True
        product["_source_url"] = urlunsplit((parts.scheme, parts.netloc, re.sub(r"\.js$", "", parts.path), "", ""))
        return [product]

    collection_path = re.sub(r"/products\.json/?$", "", urlsplit(collection_url).path)
    if not collection_path.endswith("/"):
        collection_path += "/"
    parts = urlsplit(collection_url)
    page_url = urlunsplit((parts.scheme, parts.netloc, collection_path, "", ""))
    store_root = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))

    # Shopify's public collection JSON can return up to 250 products per request.
    # A disabled endpoint can fall back to product pages, but a persistent 429 stops
    # this source to avoid multiplying requests against a throttled storefront.
    bulk_url = urljoin(store_root, f"{collection_path.lstrip('/')}products.json")
    bulk_products: list[dict[str, Any]] = []
    bulk_available = True
    for page in range(1, 31):
        try:
            response = _safe_get(session, bulk_url, params={"limit": 250, "page": page}, timeout=25)
        except requests.RequestException as exc:
            LOGGER.info("Shopify collection JSON unavailable (%s): %s", bulk_url, exc)
            bulk_available = False
            break
        try:
            if response.status_code != 200:
                if response.status_code == 429:
                    raise CatalogRateLimitedError("La boutique Shopify limite encore les requêtes après les reprises; catalogue conservé pour la prochaine actualisation.")
                LOGGER.info("Shopify collection JSON returned HTTP %s; falling back to product pages", response.status_code)
                bulk_available = False
                break
            payload = response.json()
            batch = payload.get("products") if isinstance(payload, dict) else None
            if not isinstance(batch, list):
                bulk_available = False
                break
            locale_match = re.match(r"^/([a-z]{2}(?:-[a-z]{2})?)(?=/)", collection_path, re.I)
            locale_prefix = f"{locale_match.group(1)}/" if locale_match else ""
            for product in batch:
                if isinstance(product, dict):
                    product_path = product.get("url") or f"{locale_prefix}products/{product.get('handle', '')}"
                    product["_source_url"] = urljoin(store_root, product_path)
                    product["_prices_in_cents"] = False
                    bulk_products.append(product)
            if len(batch) < 250:
                break
        except CatalogRateLimitedError:
            raise
        except (ValueError, requests.exceptions.JSONDecodeError):
            bulk_available = False
            break
        finally:
            response.close()
    else:
        bulk_available = False
    if bulk_available and bulk_products:
        return bulk_products

    handles: list[str] = []
    seen: set[str] = set()
    for page in range(1, 31):
        response = _shopify_get(session, page_url, params={"page": page})
        response.raise_for_status()
        response_parts = urlsplit(response.url)
        page_url = urlunsplit((response_parts.scheme, response_parts.netloc, response_parts.path, "", ""))
        store_root = urlunsplit((response_parts.scheme, response_parts.netloc, "/", "", ""))
        locale_match = re.match(r"^/([a-z]{2}(?:-[a-z]{2})?)(?=/)", response_parts.path, re.I)
        locale_prefix = f"{locale_match.group(1)}/" if locale_match else ""
        parser = _ProductLinkParser()
        parser.feed(response.text)
        new_handles = sorted(parser.handles - seen)
        if not new_handles:
            break
        handles.extend(new_handles)
        seen.update(new_handles)
    def fetch_product(handle: str) -> dict[str, Any]:
        product_url = urljoin(store_root, f"{locale_prefix}products/{handle}.js")
        with requests.Session() as product_session:
            product_session.headers.update({"User-Agent": UA, "Accept-Language": "en-BE,en;q=0.9", "Accept": "application/json,*/*;q=0.8"})
            canonical_url = urljoin(store_root, f"{locale_prefix}products/{handle}")
            try:
                response = _shopify_get(product_session, product_url)
                if response.status_code == 429:
                    raise CatalogRateLimitedError("Shopify limite encore les requêtes du catalogue après les reprises.")
                response.raise_for_status()
                product = response.json()
                product["_prices_in_cents"] = True
            except CatalogRateLimitedError:
                raise
            except requests.RequestException as exc:
                if exc.response is not None and exc.response.status_code == 429:
                    raise CatalogRateLimitedError("Shopify limite encore les requêtes du catalogue après les reprises.") from exc
                html_response = _safe_get(product_session, canonical_url, timeout=35)
                html_response.raise_for_status()
                product = _shopify_html_product(canonical_url, html_response.text)
                if not product:
                    raise ValueError(f"La fiche publique Shopify {canonical_url} ne contient pas de variantes structurées.")
                product.setdefault("_prices_in_cents", False)
            except ValueError:
                html_response = _safe_get(product_session, canonical_url, timeout=35)
                html_response.raise_for_status()
                product = _shopify_html_product(canonical_url, html_response.text)
                if not product:
                    raise ValueError(f"La fiche publique Shopify {canonical_url} ne contient pas de variantes structurées.")
                product.setdefault("_prices_in_cents", False)
            product["_source_url"] = canonical_url
            time.sleep(0.35)
            return product

    products: list[dict[str, Any]] = []
    # Keep product-page requests sequential to avoid triggering storefront rate limits.
    with ThreadPoolExecutor(max_workers=1) as executor:
        futures = [executor.submit(fetch_product, handle) for handle in handles]
        for future in as_completed(futures):
            products.append(future.result())
    if not products:
        raise ValueError("Aucun produit trouvé dans les pages publiques de la collection.")
    return products


def _json_ld_products(nodes: list[str]) -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []

    def visit(value: Any) -> None:
        if isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, dict):
            kind = value.get("@type", "")
            kinds = kind if isinstance(kind, list) else [kind]
            if any(str(item).rsplit("/", 1)[-1].rsplit("#", 1)[-1] == "Product" for item in kinds):
                products.append(value)
            for child in value.values():
                if isinstance(child, (dict, list)):
                    visit(child)

    for node in nodes:
        try:
            visit(json.loads(node))
        except (json.JSONDecodeError, TypeError):
            continue
    return products


def _json_ld_offers(product: dict[str, Any]) -> list[dict[str, Any]]:
    offers = product.get("offers") or []
    if isinstance(offers, dict):
        offers = offers.get("offers", []) if offers.get("@type") == "AggregateOffer" else [offers]
    return offers if isinstance(offers, list) else []


WOOCOMMERCE_CATALOG_HOSTS = {
    "fiberlogy.com", "www.fiberlogy.com", "francofil.fr", "www.francofil.fr", "nanovia.tech",
}
WOOCOMMERCE_PAGE_SIZE = 100
WOOCOMMERCE_MAX_PAGES = 30


def _woo_endpoint(source_url: str) -> tuple[str, str | None]:
    """Return a public WooCommerce Store API endpoint and an optional category slug."""
    parts = urlsplit(source_url)
    path = parts.path.rstrip("/")
    product_match = re.search(r"/product/([^/]+)$", path, re.I)
    category_match = re.search(r"/(?:product-category|category|cat)/([^/]+)$", path, re.I)
    category = category_match.group(1) if category_match else None
    prefix = ""
    if "/wp-json/" in path:
        prefix = path.split("/wp-json/", 1)[0].rstrip("/")
    endpoint = urlunsplit((parts.scheme, parts.netloc, f"{prefix}/wp-json/wc/store/v1/products", "", ""))
    if product_match:
        endpoint = f"{endpoint}/{quote(product_match.group(1), safe='')}"
    return endpoint, category


def _woo_request(session: requests.Session, endpoint: str, params: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]] | dict[str, Any], dict[str, str]]:
    response = _safe_get(session, endpoint, params=params, timeout=35, max_bytes=12 * 1024 * 1024)
    try:
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, (list, dict)):
            raise ValueError("La Store API WooCommerce a renvoyé un format inattendu.")
        return payload, {str(key).lower(): str(value) for key, value in response.headers.items()}
    except requests.exceptions.JSONDecodeError as exc:
        raise ValueError("La Store API WooCommerce ne renvoie pas de données JSON lisibles.") from exc
    finally:
        response.close()


def _woo_pages(session: requests.Session, endpoint: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    for page in range(1, WOOCOMMERCE_MAX_PAGES + 1):
        query = {**params, "page": page, "per_page": WOOCOMMERCE_PAGE_SIZE}
        payload, headers = _woo_request(session, endpoint, query)
        if not isinstance(payload, list):
            raise ValueError("La liste WooCommerce ne contient pas une collection de produits.")
        batch = [item for item in payload if isinstance(item, dict)]
        products.extend(batch)
        total_pages = headers.get("x-wp-totalpages", "")
        if total_pages.isdigit() and int(total_pages) > WOOCOMMERCE_MAX_PAGES and page == WOOCOMMERCE_MAX_PAGES:
            raise ValueError(f"La boutique annonce plus de {WOOCOMMERCE_MAX_PAGES * WOOCOMMERCE_PAGE_SIZE} références par flux; choisissez une catégorie de filament plus précise.")
        if (total_pages.isdigit() and page >= int(total_pages)) or len(batch) < WOOCOMMERCE_PAGE_SIZE:
            break
        # Keep the public API sequential and gentle; a 429 is handed back to the worker.
        time.sleep(0.35)
    return products


def _woo_price(prices: Any) -> tuple[float | None, float | None, str]:
    if not isinstance(prices, dict):
        return None, None, ""
    try:
        minor_unit = max(0, min(int(prices.get("currency_minor_unit", 2)), 6))
        divisor = 10 ** minor_unit
        current = float(prices.get("price")) / divisor
        regular = float(prices.get("regular_price")) / divisor
    except (TypeError, ValueError, OverflowError):
        return None, None, str(prices.get("currency_code") or "").upper()
    if not math.isfinite(current) or current <= 0:
        return None, None, str(prices.get("currency_code") or "").upper()
    compare = regular if math.isfinite(regular) and regular > current else None
    return round(current, 4), round(compare, 4) if compare is not None else None, str(prices.get("currency_code") or "").upper()


def _woo_product_search_text(product: dict[str, Any]) -> str:
    categories = product.get("categories") if isinstance(product.get("categories"), list) else []
    tags = product.get("tags") if isinstance(product.get("tags"), list) else []
    labels = [str(value) for value in (product.get("name"), product.get("variation"), product.get("short_description"), product.get("description"), product.get("formatted_weight")) if value]
    labels.extend(str(item.get("name") or item.get("slug") or "") for item in categories + tags if isinstance(item, dict))
    return re.sub(r"<[^>]*>", " ", " ".join(labels))


def _woo_is_filament(product: dict[str, Any]) -> bool:
    text = _woo_product_search_text(product).casefold()
    if re.search(r"\b(pellet|pellets|granule|granules|resin|printer|nozzle|spool holder|accessory|accessories)\b", text):
        return False
    return bool(re.search(r"\b(filament|pla|pet\s*[- ]?g|petg|pctg|abs|asa|tpu|pva|nylon|pc|peek|pekk|hips|polypropylene|polycarbonate)\b", text))


def _woo_weight_g(product: dict[str, Any]) -> float | None:
    text = _woo_product_search_text(product)
    weight = _esun_weight(text)
    if weight is not None:
        return weight
    for field in ("weight", "formatted_weight"):
        raw = product.get(field)
        if isinstance(raw, dict):
            value = raw.get("value")
            unit = str(raw.get("unitCode") or raw.get("unitText") or "").casefold()
            try:
                amount = float(value)
            except (TypeError, ValueError):
                continue
            multiplier = {"kg": 1000, "kgm": 1000, "g": 1, "grm": 1, "lb": 453.59237, "lbr": 453.59237, "oz": 28.349523}.get(unit)
            if multiplier:
                return round(amount * multiplier, 1)
        elif isinstance(raw, str):
            match = re.search(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|g|lb|oz)\b", raw, re.I)
            if match:
                amount = float(match.group(1).replace(",", "."))
                multiplier = {"kg": 1000, "g": 1, "lb": 453.59237, "oz": 28.349523}[match.group(2).casefold()]
                return round(amount * multiplier, 1)
    return None


def refresh_woocommerce(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Import public WooCommerce products and variants without credentials or per-product fan-out."""
    base = _clean_url(source_url)
    endpoint, category = _woo_endpoint(base)
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept": "application/json", "Accept-Language": "fr-BE,fr;q=0.8,en;q=0.7"})
    product_path = urlsplit(endpoint).path.rsplit("/", 1)[-1]
    if product_path != "products":
        payload, _ = _woo_request(session, endpoint)
        parent_products = [payload] if isinstance(payload, dict) else payload
    else:
        params = {"catalog_visibility": "visible"}
        parent_products = _woo_pages(session, endpoint, {**params, **({"category": category} if category else {})})
        if category and not parent_products:
            # Some stores use a translated display path whose API slug is different.
            parent_products = _woo_pages(session, endpoint, params)
    relevant = [item for item in parent_products if _woo_is_filament(item)]
    if not relevant:
        raise ValueError("La boutique répond, mais aucune référence de filament publique n’a été trouvée dans la catégorie.")

    parents_by_id = {str(item.get("id")): item for item in relevant if item.get("id") is not None}
    variant_rows: list[dict[str, Any]] = []
    parent_ids = [parent_id for parent_id, product in parents_by_id.items() if product.get("has_options") or product.get("type") == "variable"]
    for start in range(0, len(parent_ids), 25):
        batch_ids = parent_ids[start:start + 25]
        time.sleep(0.35)
        variants = _woo_pages(session, endpoint, {"type": "variation", "parent": ",".join(batch_ids)})
        variant_rows.extend(variants)
    variations_by_parent: dict[str, list[dict[str, Any]]] = {}
    for variant in variant_rows:
        parent_id = str(variant.get("parent") or "")
        if parent_id in parents_by_id:
            variations_by_parent.setdefault(parent_id, []).append(variant)

    records: list[dict[str, Any]] = []
    currencies: set[str] = set()

    def append_record(product: dict[str, Any], variant: dict[str, Any] | None = None) -> None:
        variant = variant or product
        name = str(product.get("name") or "").strip()
        variant_text = str(variant.get("variation") or variant.get("name") or "").strip()
        search_text = f"{name} {variant_text} {_woo_product_search_text(product)}"
        if not _woo_is_filament({**product, "variation": variant_text}):
            return
        weight = _woo_weight_g({**product, "variation": variant_text, "formatted_weight": variant.get("formatted_weight") or product.get("formatted_weight"), "weight": variant.get("weight") or product.get("weight")})
        if weight is None:
            return
        price, compare, currency = _woo_price(variant.get("prices") or product.get("prices"))
        if price is None:
            return
        if currency:
            currencies.add(currency)
        sku = str(variant.get("sku") or product.get("sku") or "").strip()
        parent_id = str(product.get("id") or "")
        variant_id = str(variant.get("id") or "")
        product_url = str(variant.get("permalink") or product.get("permalink") or base)
        color_match = re.search(r"(?:color|colour|couleur|farbe|coloris|teinte)\s*:\s*([^,;]+)", variant_text, re.I)
        color = color_match.group(1).strip() if color_match else "Coloris variables"
        fallback_key = f"{parent_id}-{variant_id or 'simple'}"
        records.append({"key": f"{source_id}:{sku or fallback_key}", "source_id": source_id,
                        "brand": re.sub(r"\s+(?:EU|Europe|US)$", "", source_name, flags=re.I).strip() or source_name,
                        "material": _catalog_material(search_text), "product": name, "sku": sku, "color": color,
                        "format": "Recharge" if re.search(r"refill|recharge|refil", search_text, re.I) else "Bobine",
                        "weight_g": round(weight, 1), "price_eur": price, "compare_at_price_eur": compare,
                        "available": bool(variant.get("is_in_stock", product.get("is_in_stock", True))),
                        "url": product_url, "fetched_at": now_iso(), "source": source_name})

    for product in relevant:
        variants = variations_by_parent.get(str(product.get("id") or ""), [])
        if variants:
            for variant in variants:
                append_record(product, variant)
        elif product.get("type") != "variable" and not product.get("has_options"):
            append_record(product)
    if not records:
        raise ValueError("Les fiches WooCommerce ne publient pas à la fois un poids et un prix de filament exploitables.")
    if len(currencies) > 1:
        raise ValueError(f"La Store API WooCommerce renvoie plusieurs devises ({', '.join(sorted(currencies))}); utilisez une URL de boutique à devise unique.")
    records = _dedupe_catalog_records(records)
    return {"products": records, "source": base, "fetched_at": now_iso(), "status": "ok", "count": len(records),
            "currency": next(iter(currencies), "")}


def _jsonld_weight_g(product: dict[str, Any]) -> float | None:
    weight = product.get("weight") or product.get("netWeight")
    if isinstance(weight, dict):
        raw_value = weight.get("value") or weight.get("amount")
        unit = str(weight.get("unitCode") or weight.get("unitText") or weight.get("unit") or "").casefold()
        try:
            amount = float(raw_value)
        except (TypeError, ValueError):
            return None
        multiplier = {"kg": 1000, "kgm": 1000, "g": 1, "grm": 1, "lb": 453.59237, "lbr": 453.59237, "oz": 28.349523}.get(unit)
        return round(amount * multiplier, 1) if multiplier else None
    if isinstance(weight, str):
        return _esun_weight(weight)
    return None


def refresh_structured_catalog(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Import a storefront page that publishes Schema.org Product and Offer data."""
    base = _clean_url(source_url)
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"})
    response = _safe_get(session, base, timeout=35)
    try:
        response.raise_for_status()
        page_url, html = response.url, response.text
    finally:
        response.close()
    parser = _EsunPageParser()
    parser.feed(html)
    products = _json_ld_products(parser.json_ld)
    if not products and parser.meta.get("og:price:amount"):
        products = [{"name": parser.meta.get("og:title", ""), "description": parser.meta.get("og:description", ""),
                     "sku": parser.meta.get("sku", ""), "url": page_url,
                     "offers": [{"price": parser.meta.get("og:price:amount"), "priceCurrency": parser.meta.get("og:price:currency", "")}]}]
    records: list[dict[str, Any]] = []
    currencies: set[str] = set()
    for product in products:
        title = str(product.get("name") or product.get("alternateName") or "").strip()
        product_url = product.get("url") or page_url
        if isinstance(product_url, dict):
            product_url = product_url.get("@id") or product_url.get("url") or page_url
        product_url = urljoin(page_url, str(product_url))
        description = re.sub(r"<[^>]*>", " ", str(product.get("description") or ""))
        weight = _jsonld_weight_g(product) or _esun_weight(f"{title} {product_url}", description, " ".join(parser.visible_text)[:5000])
        if weight is None:
            continue
        offers = _json_ld_offers(product)
        raw_offers = product.get("offers")
        if not offers and isinstance(raw_offers, dict) and raw_offers.get("lowPrice") is not None:
            offers = [{"price": raw_offers.get("lowPrice"), "priceCurrency": raw_offers.get("priceCurrency"),
                       "availability": raw_offers.get("availability"), "sku": raw_offers.get("sku")}]
        material = _catalog_material(title + " " + description)
        if material == "Filament" and "filament" not in (title + " " + description + " " + product_url).casefold():
            continue
        for index, offer in enumerate(offers):
            if not isinstance(offer, dict):
                continue
            try:
                price = float(str(offer.get("price") or offer.get("lowPrice") or "").replace(",", "."))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(price) or price <= 0:
                continue
            currency = str(offer.get("priceCurrency") or product.get("priceCurrency") or "").upper()
            if currency:
                currencies.add(currency)
            sku = str(offer.get("sku") or product.get("sku") or product.get("productID") or "")
            offer_name = str(offer.get("name") or "").strip()
            handle = urlsplit(product_url).path.rstrip("/").rsplit("/", 1)[-1]
            raw_brand = product.get("brand") or product.get("manufacturer") or source_name
            if isinstance(raw_brand, list):
                raw_brand = raw_brand[0] if raw_brand else source_name
            if isinstance(raw_brand, dict):
                raw_brand = raw_brand.get("name") or raw_brand.get("@id") or source_name
            records.append({"key": f"{source_id}:{sku or handle}-{index}", "source_id": source_id,
                            "brand": re.sub(r"\s+(?:EU|Europe|US)$", "", str(raw_brand), flags=re.I).strip() or source_name,
                            "material": material, "product": title, "sku": sku,
                            "color": str(offer.get("color") or product.get("color") or offer_name or "Coloris variables"),
                            "format": "Recharge" if re.search(r"refill|recharge|refil", title + " " + offer_name, re.I) else "Bobine",
                            "weight_g": round(weight, 1), "price_eur": round(price, 2), "compare_at_price_eur": None,
                            "available": str(offer.get("availability") or "").casefold().endswith("instock"),
                            "url": product_url, "fetched_at": now_iso(), "source": source_name})
    if not records:
        raise ValueError("La page ne publie pas de références avec prix et poids dans ses données produit publiques.")
    if len(currencies) > 1:
        raise ValueError(f"La page renvoie plusieurs devises ({', '.join(sorted(currencies))}); utilisez une région de boutique unique.")
    records = _dedupe_catalog_records(records)
    return {"products": records, "source": page_url, "fetched_at": now_iso(), "status": "ok", "count": len(records),
            "currency": next(iter(currencies), "")}


def _esun_weight(title: str, description: str = "", visible_text: str = "") -> float | None:
    # Magento handles encode decimal sizes as "2dot5kg". Only trust any unit
    # mentioned in the product name/handle; descriptions also contain test loads
    # such as "2.16 kg" which are not the spool's net weight.
    name = re.sub(r"(\d+)dot(\d+)\s*(kg|g)\b", r"\1.\2\3", title.replace("\xa0", " "), flags=re.I)
    multipack = re.search(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|g)\s*[x×]\s*(\d+)\b", name, re.I)
    if multipack:
        value = float(multipack.group(1).replace(",", "."))
        grams = value * (1000 if multipack.group(2).lower() == "kg" else 1) * int(multipack.group(3))
        return round(grams, 1)
    unit_pattern = r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(kg|g)(?![a-z])(?!\s*/)"
    match = re.search(unit_pattern, name, re.I)
    if match:
        value = float(match.group(1).replace(",", "."))
        return round(value * (1000 if match.group(2).lower() == "kg" else 1), 1)
    labelled_pattern = r"(?:net\s*(?:weight|wt)|weight|spool(?:\s+weight)?|filament\s+weight)[^\d]{0,40}(\d+(?:[.,]\d+)?)\s*(kg|g)(?![a-z])(?!\s*/)"
    for source in (description, visible_text):
        match = re.search(labelled_pattern, source, re.I)
        if match:
            value = float(match.group(1).replace(",", "."))
            return round(value * (1000 if match.group(2).lower() == "kg" else 1), 1)
    return None


def refresh_esun(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Read the current public eSUN EU catalogue (Magento storefront, not Shopify)."""
    base = normalize_esun_url(source_url)
    root_parts = urlsplit(base)
    site_root = urlunsplit((root_parts.scheme, root_parts.netloc, "", "", ""))
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "fr-BE,fr;q=0.9,en;q=0.8", "Accept": "text/html,application/xhtml+xml"})
    product_urls: set[str] = set()
    listing_pages: list[_EsunPageParser] = []
    for page in range(1, 51):
        page_url = base if page == 1 else f"{base}{'&' if '?' in base else '?'}p={page}"
        response = _safe_get(session, page_url, timeout=35)
        response.raise_for_status()
        parsed = _EsunPageParser()
        parsed.feed(response.text)
        new_links = {urljoin(site_root, link) for link in parsed.product_links} - product_urls
        if not new_links and page > 1:
            break
        product_urls.update(new_links)
        listing_pages.append(parsed)
        time.sleep(0.15)
    if not product_urls:
        raise ValueError("La page eSUN ne contient aucun lien produit exploitable; utilisez l’URL officielle https://eu.esun3d.com/filaments.")

    product_data = _json_ld_products([node for page in listing_pages for node in page.json_ld])
    pages_by_url: dict[str, _EsunPageParser] = {}
    magento_records: list[dict[str, Any]] = []
    listing_has_prices = any(any(offer.get("price") is not None for offer in _json_ld_offers(product)) for product in product_data)
    listing_has_weights = any(_esun_weight(str(product.get("name") or ""), str(product.get("description") or "")) is not None for product in product_data)
    if not product_data or not listing_has_prices or not listing_has_weights:
        product_data = []
        def fetch_esun_product(product_url: str) -> tuple[str, str]:
            with requests.Session() as product_session:
                product_session.headers.update(session.headers)
                response = _safe_get(product_session, product_url, timeout=35)
                try:
                    response.raise_for_status()
                    page_html = response.text
                finally:
                    response.close()
                time.sleep(0.35)
                return product_url, page_html

        product_pages: dict[str, _EsunPageParser] = {}
        with ThreadPoolExecutor(max_workers=1) as executor:
            futures = [executor.submit(fetch_esun_product, product_url) for product_url in sorted(product_urls)]
            for future in as_completed(futures):
                product_url, html = future.result()
                parsed = _EsunPageParser()
                parsed.feed(html)
                product_pages[product_url] = parsed
        for product_url in sorted(product_pages):
            parsed = product_pages[product_url]
            pages_by_url[product_url] = parsed
            product_configs = _magento_json_configs(parsed.magento_json)
            for config in product_configs:
                option_prices = config.get("optionPrices") or {}
                skus = config.get("sku") if isinstance(config.get("sku"), dict) else {}
                all_salable = {
                    str(variant_id)
                    for options in (config.get("salable") or {}).values()
                    if isinstance(options, dict)
                    for variant_ids in options.values()
                    if isinstance(variant_ids, list)
                    for variant_id in variant_ids
                }
                product_title = parsed.meta.get("og:title") or unescape(urlsplit(product_url).path.rsplit("/", 1)[-1].replace("-", " "))
                product_description = parsed.meta.get("og:description", "")
                base_weight = _esun_weight(product_title + " " + product_url, product_description, " ".join(parsed.visible_text))
                for variant_id, option_price in option_prices.items():
                    if not isinstance(option_price, dict):
                        continue
                    amount = (option_price.get("finalPrice") or {}).get("amount")
                    try:
                        price = float(amount)
                    except (TypeError, ValueError):
                        continue
                    option_values = _magento_option_values(config, str(variant_id))
                    variant_label = " ".join(option_values.values())
                    sku = str(skus.get(str(variant_id)) or "")
                    weight = _esun_weight(product_title + " " + product_url + " " + variant_label, product_description)
                    if weight is None:
                        weight = base_weight
                    if weight is None and re.search(r"(?:pla|petg|abs|asa|tpu|pva|nylon|pc|peek)", product_title + product_url, re.I):
                        # The EU store's standard filament spool is 1 kg; sizes other
                        # than that are published in the product name or URL.
                        weight = 1000.0
                    if not weight or price <= 0:
                        continue
                    color = next((value for label, value in option_values.items() if re.search(r"color|colour|farbe|couleur", label, re.I)), "")
                    if not color:
                        color = variant_label or "Coloris variables"
                    old_price = ((option_price.get("oldPrice") or {}).get("amount"))
                    format_name = "Recharge" if re.search(r"refil|recharge", product_title + " " + product_url, re.I) else "Bobine"
                    material = _catalog_material(product_title)
                    magento_records.append({"key": f"{source_id}:{sku or variant_id}", "source_id": source_id,
                                            "brand": source_name, "material": material, "product": product_title,
                                            "sku": sku, "color": color, "format": format_name,
                                            "weight_g": round(weight, 1), "price_eur": round(price, 2),
                                            "compare_at_price_eur": round(float(old_price), 2) if old_price else None,
                                            "available": str(variant_id) in all_salable if all_salable else True,
                                            "url": product_url, "fetched_at": now_iso(), "source": source_name})
            if product_configs and any(record["url"] == product_url for record in magento_records):
                continue
            detail_products = _json_ld_products(parsed.json_ld)
            if detail_products:
                product_data.extend(detail_products)
            else:
                price = parsed.meta.get("product:price:amount") or parsed.meta.get("og:price:amount") or parsed.meta.get("price")
                if price:
                    product_data.append({"name": parsed.meta.get("og:title", ""), "url": product_url,
                                         "sku": parsed.meta.get("sku", ""), "offers": [{"price": price,
                                         "priceCurrency": parsed.meta.get("product:price:currency") or parsed.meta.get("og:price:currency") or "EUR"}]})
    if not product_data and not magento_records:
        raise ValueError("eSUN répond, mais ne publie pas de données produit structurées lisibles par l’importeur.")

    records: list[dict[str, Any]] = list(magento_records)
    for index, product in enumerate(product_data):
        title = str(product.get("name") or product.get("alternateName") or "").strip()
        product_url = str(product.get("url") or "")
        if not product_url.startswith("http"):
            product_url = urljoin(site_root, product_url or sorted(product_urls)[min(index, len(product_urls)-1)])
        offers = _json_ld_offers(product)
        page = pages_by_url.get(product_url)
        if page is None:
            page = pages_by_url.get(urljoin(site_root, urlsplit(product_url).path))
        metadata = page.meta if page else {}
        visible_text = " ".join(page.visible_text) if page else ""
        if not title:
            title = metadata.get("og:title") or unescape(urlsplit(product_url).path.rsplit("/", 1)[-1].replace("-", " "))
        if not offers:
            price_value = (metadata.get("product:price:amount") or metadata.get("og:price:amount") or metadata.get("price"))
            if price_value:
                offers = [{"price": price_value, "priceCurrency": metadata.get("product:price:currency") or metadata.get("og:price:currency") or "EUR"}]
        variants = [offer for offer in offers if isinstance(offer, dict) and offer.get("price") is not None]
        for variant_index, offer in enumerate(variants):
            currency = str(offer.get("priceCurrency") or product.get("priceCurrency") or "EUR").upper()
            if currency != "EUR":
                continue
            try:
                price = float(str(offer["price"]).replace(",", "."))
            except (TypeError, ValueError):
                continue
            weight = _esun_weight(title + " " + product_url, str(product.get("description") or ""), visible_text[:6000])
            if weight is None:
                if re.search(r"(?:pla|petg|abs|asa|tpu|pva|nylon|pc|peek)", title + " " + product_url, re.I):
                    weight = 1000.0
                else:
                    continue
            sku = str(offer.get("sku") or product.get("sku") or "")
            color = str(offer.get("color") or product.get("color") or "Coloris variables")
            offer_name = str(offer.get("name") or "")
            if offer_name and offer_name.casefold() != title.casefold():
                color = offer_name
            available = str(offer.get("availability") or "").lower().endswith("instock")
            handle = urlsplit(product_url).path.rstrip("/").rsplit("/", 1)[-1]
            records.append({"key": f"{source_id}:{sku or handle}-{variant_index}", "source_id": source_id,
                            "brand": source_name, "material": str(product.get("category") or title.split()[0]),
                            "product": title, "sku": sku, "color": color, "format": "Recharge" if "refil" in title.lower() else "Bobine",
                            "weight_g": weight, "price_eur": round(price, 2), "compare_at_price_eur": None,
                            "available": available, "url": product_url, "fetched_at": now_iso(), "source": source_name})
    if not records:
        raise ValueError("Aucune référence eSUN avec prix en EUR exploitable n’a été trouvée.")
    brand = re.sub(r"\s+(?:EU|Europe|Belgique)$", "", source_name, flags=re.I).strip()
    for record in records:
        record["brand"] = brand or source_name
    records = _dedupe_catalog_records(records)
    return {"products": records, "source": base, "fetched_at": now_iso(), "status": "ok", "count": len(records)}


def refresh_bambu(source_url: str | None = None, source_name: str = "Bambu Lab EU", source_id: str = "bambu-eu") -> dict[str, Any]:
    url = _clean_url(source_url or os.getenv("BAMBU_COLLECTION_URL", "https://bambulab-eu.myshopify.com/en-be/collections/bambu-lab-3d-printer-filament"))
    host = (urlsplit(url).hostname or "").lower()
    if host in {"arianeplast.com", "www.arianeplast.com"}:
        return refresh_arianeplast(url, source_name, source_id)
    if host in {"www.esun3dstoreeu.com", "esun3dstoreeu.com", "eu.esun3dstore.com", "eu.esun3d.com", "www.esun3d.com", "esun3d.com"}:
        return refresh_esun(url, source_name, source_id)
    if host in WOOCOMMERCE_CATALOG_HOSTS:
        return refresh_woocommerce(url, source_name, source_id)
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "en-BE,en;q=0.9", "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"})
    parts = urlsplit(url)
    # Bambu's old EU host returns 404. Use its current Shopify storefront host.
    if parts.hostname == "eu.store.bambulab.com":
        url = urlunsplit((parts.scheme, "bambulab-eu.myshopify.com", parts.path, parts.query, ""))
        parts = urlsplit(url)
    if parts.hostname == "bambulab-eu.myshopify.com" and not re.match(r"^/[a-z]{2}(?:-[a-z]{2})?(?:/|$)", parts.path, re.I):
        url = urlunsplit((parts.scheme, parts.netloc, f"/en-be{parts.path}", parts.query, ""))
    collection_path = re.sub(r"/products\.json/?$", "", urlsplit(url).path)
    url = urlunsplit((urlsplit(url).scheme, urlsplit(url).netloc, collection_path, "", ""))
    try:
        products = _products_from_shopify_pages(session, url)
    except CatalogRateLimitedError:
        raise
    except (requests.RequestException, ValueError) as exc:
        raise ValueError(f"Pages publiques/API produit Shopify ({url}): {exc}") from exc
    records: list[dict[str, Any]] = []
    shop_parts = urlsplit(url)
    for product in products:
        title = str(product.get("title") or "")
        body = re.sub(r"<[^>]+>", " ", str(product.get("body_html") or product.get("description") or ""))
        combined = f"{title} {body} {product.get('product_type') or product.get('type', '')}".lower()
        if "filament" not in combined and not any(x in combined for x in ("pla", "petg", "abs", "asa", "tpu", "nylon", "polycarbonate", "support")):
            continue
        product_path = product.get("url") or f"/products/{product.get('handle', '')}"
        options = product.get("options", [])
        option_names = [str(o.get("name", "")) if isinstance(o, dict) else str(o) for o in options]
        color_option = next((name for name in option_names if any(x in name.lower() for x in ("color", "colour", "farbe", "couleur"))), None)
        material = str(product.get("product_type") or product.get("type") or title.split("-")[0]).strip()
        for variant in product.get("variants", []):
            option_values = variant.get("options") or [variant.get(f"option{i}") for i in range(1, 4)]
            color = ""
            if color_option:
                for i, option_name in enumerate(option_names):
                    if option_name == color_option and i < len(option_values):
                        color = str(option_values[i])
            if not color:
                color = str(variant.get("title") or "")
            sku = str(variant.get("sku") or "")
            price = float(variant.get("price") or 0)
            compare = variant.get("compare_at_price")
            if product.get("_prices_in_cents"):
                price /= 100
                compare = float(compare) / 100 if compare else None
            weight = _weight_g(variant, product)
            if price <= 0 or not weight:
                continue
            records.append({
                "key": f"{source_id}:{sku or f'{product.get('id')}-{variant.get('id')}'}",
                "source_id": source_id,
                "brand": source_name.replace(" EU", "").replace(" Europe", ""),
                "material": material,
                "product": title,
                "sku": sku,
                "color": color,
                "format": _format(product, variant),
                "weight_g": round(weight, 1),
                "price_eur": round(price, 2),
                "compare_at_price_eur": round(float(compare), 2) if compare else None,
                "available": bool(variant.get("available")),
                "url": str(product.get("_source_url") or f"{shop_parts.scheme}://{shop_parts.netloc}{product_path}"),
                "fetched_at": now_iso(),
                "source": source_name,
            })
    if not records:
        raise ValueError("Le flux Bambu Lab ne contient aucun filament tarifé exploitable; les données existantes sont conservées.")
    records = _dedupe_catalog_records(records)
    return {"products": records, "source": url, "fetched_at": now_iso(), "status": "ok", "count": len(records)}


def refresh_catalog_source(source_url: str, source_name: str, source_id: str) -> dict[str, Any]:
    """Use a native adapter, then public WooCommerce or Schema.org product data."""
    host = (urlsplit(source_url).hostname or "").lower()
    if host in {"prusa3d.com", "www.prusa3d.com"}:
        return refresh_prusament(source_url, source_name, source_id)
    if host in {"store.ultimaker.com", "www.store.ultimaker.com"}:
        return refresh_ultimaker(source_url, source_name, source_id)
    if host in {"colorfabb.com", "www.colorfabb.com"}:
        return refresh_colorfabb(source_url, source_name, source_id)
    try:
        return refresh_bambu(source_url=source_url, source_name=source_name, source_id=source_id)
    except CatalogRateLimitedError:
        raise
    except (requests.RequestException, ValueError) as storefront_error:
        host = (urlsplit(source_url).hostname or "").lower()
        woo_error: Exception | None = None
        if host not in WOOCOMMERCE_CATALOG_HOSTS:
            try:
                return refresh_woocommerce(source_url, source_name, source_id)
            except CatalogRateLimitedError:
                raise
            except (requests.RequestException, ValueError) as exc:
                woo_error = exc
        try:
            return refresh_structured_catalog(source_url, source_name, source_id)
        except CatalogRateLimitedError:
            raise
        except (requests.RequestException, ValueError) as structured_error:
            woo_message = f" Store API WooCommerce : {str(woo_error)[:200]}" if woo_error else ""
            raise ValueError(
                f"Aucun flux de catalogue pris en charge n’a abouti. Boutique : {str(storefront_error)[:200]}{woo_message} "
                f"Données produit structurées : {str(structured_error)[:240]}"
            ) from structured_error


def _catalog_brand_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


# Brand aliases are kept separate from source adapters: recognizing a name does
# not imply that every manufacturer's shop exposes a complete public catalogue.
# Supported public formats currently include Shopify, eSUN/Magento, ArianePlast/
# PrestaShop, WooCommerce Store API and Schema.org product data.
CATALOG_DISCOVERY_BRANDS: tuple[dict[str, Any], ...] = (
    {"name": "Bambu Lab EU", "aliases": ("Bambu Lab", "Bambu", "Bambulab"), "url": "https://bambulab-eu.myshopify.com/en-be/collections/bambu-lab-3d-printer-filament", "region": "Europe", "currency": "EUR"},
    {"name": "SUNLU Europe", "aliases": ("SUNLU",), "url": "https://fr.store.sunlu.com/en/collections/3d-printer-filament", "region": "Europe", "currency": "EUR"},
    {"name": "eSUN Europe", "aliases": ("eSUN", "e sun"), "url": "https://eu.esun3d.com/filaments", "region": "Europe", "currency": "EUR"},
    {"name": "Polymaker Europe", "aliases": ("Polymaker", "Panchroma"), "url": "https://shop.polymaker.com/en-eu/collections/polymaker-3d-printer-filament", "region": "Europe", "currency": "EUR"},
    {"name": "Overture Europe", "aliases": ("Overture",), "url": "https://overture3d.com/en-eu/collections/compare-filament", "region": "Europe", "currency": "EUR"},
    {"name": "Hatchbox US", "aliases": ("Hatchbox",), "url": "https://www.hatchbox3d.com/collections/all-filaments", "region": "États-Unis", "currency": "USD"},
    {"name": "Eryone", "aliases": ("Eryone",), "url": "https://eryone3d.com/collections/filament", "region": "International", "currency": "USD"},
    {"name": "Geeetech", "aliases": ("Geeetech",), "url": "https://www.geeetech.com/collections/general-filaments", "region": "International", "currency": "USD"},
    {"name": "JAYO", "aliases": ("Jayo",), "url": "https://store.jayo3d.com/collections/filament", "region": "International", "currency": "USD"},
    {"name": "Creality Europe", "aliases": ("Creality",), "url": "https://creality3dofficial.eu/collections/filaments", "region": "Europe", "currency": "EUR"},
    {"name": "ELEGOO Europe", "aliases": ("Elegoo",), "url": "https://eu.elegoo.com/collections/filaments", "region": "Europe", "currency": "EUR"},
    {"name": "Anycubic Europe", "aliases": ("Anycubic",), "url": "https://eu.anycubic3d.com/collections/filaments", "region": "Europe", "currency": "EUR"},
    {"name": "Flashforge Europe", "aliases": ("Flashforge",), "url": "https://eu.flashforge.com/en-eu/collections/filament", "region": "Europe", "currency": "EUR"},
    {"name": "Raise3D Europe", "aliases": ("Raise3D",), "url": "https://eushop.raise3d.com/collections/filaments", "region": "Europe", "currency": "EUR"},
    {"name": "Fillamentum Europe", "aliases": ("Fillamentum",), "url": "https://shop.fillamentum.com/collections/all", "region": "Europe", "currency": "EUR"},
    {"name": "ArianePlast", "aliases": ("ArianePlast", "Ariane Plast"), "url": "https://www.arianeplast.com/fr/brand/2-arianeplast", "region": "France", "currency": "EUR"},
    {"name": "Recreus Europe", "aliases": ("Recreus",), "url": "https://recreus.com/en/collections/filaments", "region": "Europe", "currency": "EUR"},
    {"name": "3DXTech US", "aliases": ("3DXTech", "3DX Tech"), "url": "https://www.3dxtech.com/collections/all", "region": "États-Unis", "currency": "USD"},
    {"name": "Protopasta US", "aliases": ("Protopasta", "Proto-pasta", "Proto Pasta"), "url": "https://proto-pasta.com/collections/all", "region": "États-Unis", "currency": "USD"},
    {"name": "Amolen US", "aliases": ("Amolen",), "url": "https://www.amolen.com/collections/all-product", "region": "États-Unis", "currency": "USD"},
    {"name": "Cookiecad US", "aliases": ("Cookiecad",), "url": "https://cookiecad.com/collections/3d-printer-filament-1kg-spools", "region": "États-Unis", "currency": "USD"},
    {"name": "Prusament", "aliases": ("Prusament",), "url": "https://www.prusa3d.com/category/prusament/", "region": "Europe", "currency": ""},
    {"name": "UltiMaker", "aliases": ("UltiMaker", "Ultimaker"), "url": "https://store.ultimaker.com/3d-printer-materials", "region": "", "currency": ""},
    {"name": "Zortrax", "aliases": ("Zortrax",), "url": "https://store.zortrax.com/materials", "region": "Europe", "currency": ""},
    {"name": "FormFutura", "aliases": ("FormFutura", "Form Futura"), "url": "https://www.formfutura.com/shop", "region": "Europe", "currency": ""},
    {"name": "ColorFabb", "aliases": ("ColorFabb", "Color Fabb"), "url": "https://colorfabb.com/filaments", "region": "Europe", "currency": ""},
    {"name": "Fiberlogy Europe", "aliases": ("Fiberlogy",), "url": "https://fiberlogy.com/en/store/", "region": "Europe", "currency": ""},
    {"name": "Spectrum Filaments", "aliases": ("Spectrum Filaments", "Spectrum"), "url": "https://shop.spectrumfilaments.com/collections/all", "region": "Europe", "currency": ""},
    {"name": "Rosa3D", "aliases": ("Rosa3D", "ROSA3D"), "url": "https://www.rosa3d.pl/en/filaments", "region": "Europe", "currency": ""},
    {"name": "Extrudr Europe", "aliases": ("Extrudr",), "url": "https://extrudr.com/en/at/collection/filament/", "region": "Europe", "currency": "EUR"},
    {"name": "Francofil France", "aliases": ("Francofil",), "url": "https://francofil.fr/en/product-category/filaments/", "region": "France", "currency": ""},
    {"name": "Dailyfil", "aliases": ("Dailyfil",), "url": "", "region": "", "currency": ""},
    {"name": "Reflow", "aliases": ("Reflow",), "url": "", "region": "", "currency": ""},
    {"name": "BASF Forward AM", "aliases": ("BASF Forward AM", "Forward AM"), "url": "", "region": "", "currency": ""},
    {"name": "Nanovia France", "aliases": ("Nanovia",), "url": "https://nanovia.tech/en/cat/filament-en/", "region": "France", "currency": ""},
    {"name": "Kimya", "aliases": ("Kimya",), "url": "", "region": "", "currency": ""},
    {"name": "MatterHackers US", "aliases": ("MatterHackers", "Matter Hackers"), "url": "https://www.matterhackers.com/store/b/filament", "region": "États-Unis", "currency": "USD"},
    {"name": "Taulman3D", "aliases": ("Taulman3D", "Taulman 3D"), "url": "", "region": "", "currency": ""},
    {"name": "NinjaTek US", "aliases": ("NinjaTek", "Ninja Tek"), "url": "https://ninjatek.com/shop/", "region": "États-Unis", "currency": "USD"},
    {"name": "igus US", "aliases": ("Igus", "IGUS"), "url": "https://www.igus.com/3d-printing-material/3d-printer-filament", "region": "États-Unis", "currency": "USD"},
)

CATALOG_BRAND_PROFILES: dict[str, dict[str, Any]] = {
    _catalog_brand_key(alias): profile
    for profile in CATALOG_DISCOVERY_BRANDS
    for alias in profile["aliases"]
}
CATALOG_DISCOVERY_SEEDS: dict[str, dict[str, str]] = {
    alias: {"name": str(profile["name"]), "url": str(profile["url"]),
            "region": str(profile["region"]), "currency": str(profile["currency"])}
    for alias, profile in CATALOG_BRAND_PROFILES.items() if profile.get("url")
}


def _is_catalog_product_path(path: str) -> bool:
    return bool(re.search(r"/(?:products?/|product-eng-\d+|eng_m_[^/]+|\d+-[^/]+\.html)(?:[^/]*)$", path, re.I))


def _is_catalog_collection_path(path: str) -> bool:
    return bool(re.search(r"/(?:collections?|product-category|category|cat|store|shop|materials?)(?:/|$)|(?:^|[/_-])(?:filaments?|materials?)(?:[-_/]|$)", path, re.I))

_CATALOG_CURRENCIES = {
    "EUR": ("€", "Europe"), "USD": ("$", "États-Unis"), "GBP": ("£", "Royaume-Uni"),
    "CHF": ("CHF", "Suisse"), "CAD": ("CA$", "Canada"), "AUD": ("AU$", "Australie"), "JPY": ("¥", "Japon"),
    "PLN": ("zł", "Pologne"),
}


def _catalog_market(url: str, hint: dict[str, str] | None = None) -> tuple[str, str, str]:
    if hint:
        currency = str(hint.get("currency") or "").upper()
        region = str(hint.get("region") or "")
        if currency in _CATALOG_CURRENCIES:
            market_locale = re.search(r"/(?:[a-z]{2})-([a-z]{2})(?:/|$)", urlsplit(url).path.lower())
            if region == "Europe" and market_locale and market_locale.group(1) == "be":
                region = "Belgique"
            elif currency == "PLN" and region == "Europe":
                region = "Pologne"
            return currency, _CATALOG_CURRENCIES[currency][0], region or _CATALOG_CURRENCIES[currency][1]
    parts = urlsplit(url)
    path = parts.path.lower()
    query = parse_qs(parts.query)
    query_currency = str((query.get("currency") or query.get("currency_code") or [""])[0]).upper()
    if query_currency in _CATALOG_CURRENCIES:
        country = str((query.get("country") or query.get("market") or [""])[0]).upper()
        query_region = {"BE": "Belgique", "EU": "Europe", "US": "États-Unis", "GB": "Royaume-Uni",
                        "UK": "Royaume-Uni", "CH": "Suisse", "CA": "Canada", "AU": "Australie", "JP": "Japon"}.get(country)
        return query_currency, _CATALOG_CURRENCIES[query_currency][0], query_region or _CATALOG_CURRENCIES[query_currency][1]
    locale_markets = {
        "be": ("EUR", "€", "Belgique"), "eu": ("EUR", "€", "Europe"),
        "us": ("USD", "$", "États-Unis"), "gb": ("GBP", "£", "Royaume-Uni"),
        "uk": ("GBP", "£", "Royaume-Uni"), "ch": ("CHF", "CHF", "Suisse"),
        "ca": ("CAD", "CA$", "Canada"), "au": ("AUD", "AU$", "Australie"),
    }
    locale = re.search(r"/(?:[a-z]{2})-([a-z]{2})(?:/|$)", path)
    if locale and locale.group(1) in locale_markets:
        return locale_markets[locale.group(1)]
    host = (parts.hostname or "").lower()
    if host in {"fr.store.sunlu.com", "www.arianeplast.com", "arianeplast.com"}:
        return ("EUR", "€", "Europe") if "sunlu.com" in host else ("EUR", "€", "Belgique")
    if host.endswith(".eu") or host.startswith("eu."):
        return "EUR", "€", "Europe"
    if host.endswith(".be"):
        return "EUR", "€", "Belgique"
    return "", "À confirmer", "À confirmer"


def _catalog_sitemap_urls(session: requests.Session, root: str, limit: int = 5) -> list[str]:
    """Read a small same-host slice of public sitemaps without following off-site links."""
    pending = [urljoin(root, "sitemap.xml")]
    seen_sitemaps: set[str] = set()
    found: list[str] = []
    host = (urlsplit(root).hostname or "").lower()
    while pending and len(seen_sitemaps) < limit:
        sitemap_url = pending.pop(0)
        if sitemap_url in seen_sitemaps or (urlsplit(sitemap_url).hostname or "").lower() != host:
            continue
        seen_sitemaps.add(sitemap_url)
        try:
            response = _safe_get(session, sitemap_url, timeout=20, max_bytes=5 * 1024 * 1024)
            if response.status_code != 200:
                response.close()
                continue
            try:
                document = ET.fromstring(response.content, forbid_dtd=True, forbid_entities=True, forbid_external=True)
            finally:
                response.close()
        except CatalogRateLimitedError:
            raise
        except (requests.RequestException, ValueError, ET.ParseError):
            continue
        locations = [str(element.text or "").strip() for element in document.iter() if element.tag.lower().endswith("loc")]
        is_index = document.tag.lower().endswith("sitemapindex")
        if is_index:
            pending.extend(url for url in locations if (urlsplit(url).hostname or "").lower() == host)
        else:
            found.extend(url for url in locations if (urlsplit(url).hostname or "").lower() == host)
    return found


def discover_catalog_sources(query: str, configured_sources: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Find and preview public filament catalogues for an administrator."""
    value = query.strip()
    if not value or len(value) > 500:
        raise ValueError("Saisissez une marque connue ou une URL HTTPS publique.")
    hint: dict[str, str] | None = None
    provided_url = value.lower().startswith("https://")
    if provided_url:
        base_url = validate_catalog_url(value)
        name = urlsplit(base_url).hostname or "Catalogue"
    else:
        normalized = _catalog_brand_key(value)
        known_key = next((key for key in sorted(CATALOG_BRAND_PROFILES, key=len, reverse=True)
                          if normalized == key or normalized.startswith(key + " ")), "")
        known_profile = CATALOG_BRAND_PROFILES.get(known_key)
        configured = None
        for item in configured_sources or []:
            source_name = _catalog_brand_key(str(item.get("name") or ""))
            if source_name and (normalized in source_name or source_name in normalized):
                configured = item
                break
        if configured and str(configured.get("url") or "").startswith("https://"):
            base_url = validate_catalog_url(str(configured["url"]))
            hint = {key: str(configured.get(key) or "") for key in ("currency", "region")}
            name = str(configured.get("name") or value)
        elif known_profile and known_profile.get("url"):
            hint = {key: str(known_profile.get(key) or "") for key in ("currency", "region")}
            base_url = validate_catalog_url(str(known_profile["url"]))
            name = str(known_profile["name"])
        elif known_profile:
            raise ValueError(
                f"{known_profile['name']} est reconnu, mais nous n’avons pas encore confirmé de flux public automatisable pour sa boutique. "
                "Collez l’URL HTTPS publique d’une collection ou d’une fiche produit. Les formats pris en charge comprennent "
                "Shopify, la Store API publique WooCommerce, eSUN/Magento, ArianePlast/PrestaShop et les fiches Schema.org."
            )
        else:
            raise ValueError("Cette marque n’est pas dans la liste reconnue. Collez l’URL HTTPS publique de sa page catalogue.")

    parts = urlsplit(base_url)
    root = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
    candidate_urls: list[str] = []
    if _is_catalog_collection_path(parts.path) or _is_catalog_product_path(parts.path) or parts.hostname in {
        "eu.esun3d.com", "www.arianeplast.com", "arianeplast.com"
    }:
        candidate_urls.append(urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")))

    sitemap_errors: list[str] = []
    sitemap_retry_after_seconds = 0
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept": "application/xml,text/xml,*/*;q=0.8"})
    try:
        paths = _catalog_sitemap_urls(session, root)
    except CatalogRateLimitedError as exc:
        paths = []
        sitemap_errors.append(str(exc))
        sitemap_retry_after_seconds = int(exc.retry_after_seconds)
    terms = ("filament", "pla", "petg", "abs", "asa", "tpu", "nylon", "pva", "polymaker")
    sitemap_candidates: list[str] = []
    for candidate in paths:
        path = urlsplit(candidate).path.lower()
        if not (_is_catalog_collection_path(path) or _is_catalog_product_path(path)) or not any(term in path for term in terms):
            continue
        normalized = urlunsplit((urlsplit(candidate).scheme, urlsplit(candidate).netloc, urlsplit(candidate).path, "", ""))
        if normalized not in candidate_urls and normalized not in sitemap_candidates:
            sitemap_candidates.append(normalized)
    # Collections provide broader coverage; individual product pages can fill gaps
    # when a manufacturer keeps products such as PETG Basic outside the main range.
    collections = sorted((item for item in sitemap_candidates if _is_catalog_collection_path(urlsplit(item).path)), key=str.casefold)[:1]
    products = sorted(
        (item for item in sitemap_candidates if _is_catalog_product_path(urlsplit(item).path)),
        key=lambda item: ("petg-basic" not in urlsplit(item).path.lower(), item.casefold()),
    )[:5]
    candidate_urls = list(dict.fromkeys(candidate_urls + collections + products))[:7]
    candidates: list[dict[str, Any]] = []
    errors = list(sitemap_errors)
    retry_after_seconds = sitemap_retry_after_seconds
    covered_products: set[tuple[str, str]] = set()

    def product_identity(product_url: str) -> tuple[str, str]:
        product_parts = urlsplit(product_url)
        product_path = re.sub(r"^/[a-z]{2}(?:-[a-z]{2})?(?=/)", "", product_parts.path, flags=re.I)
        product_path = re.sub(r"\.js$", "", product_path, flags=re.I).rstrip("/").lower()
        return (product_parts.hostname or "").lower(), product_path

    for index, candidate_url in enumerate([] if retry_after_seconds else candidate_urls):
        kind = "product" if _is_catalog_product_path(urlsplit(candidate_url).path) else "collection"
        if kind == "product" and product_identity(candidate_url) in covered_products:
            continue
        candidate_id = f"catalog-preview-{index + 1}"
        try:
            preview = refresh_catalog_source(candidate_url, name, candidate_id)
            currency_hint = str(preview.get("currency") or (hint or {}).get("currency") or "")
            market_hint = {**(hint or {}), "currency": currency_hint}
            currency, symbol, region = _catalog_market(candidate_url, market_hint)
            if kind == "collection":
                covered_products.update(product_identity(str(product.get("url") or ""))
                                        for product in preview.get("products", []) if product.get("url"))
                candidates = [candidate for candidate in candidates
                              if candidate.get("kind") != "product" or product_identity(str(candidate.get("url") or "")) not in covered_products]
            item_label = str((preview.get("products") or [{}])[0].get("product") or "").strip() if kind == "product" else ""
            if not item_label:
                item_label = urlsplit(candidate_url).path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").replace("_", " ").title()
            candidates.append({
                "name": name, "url": preview.get("source", candidate_url),
                "kind": kind, "label": f"{kind.title()} · {item_label}",
                "references": int(preview.get("count") or len(preview.get("products") or [])),
                "currency": currency, "currency_symbol": symbol, "region": region,
            })
        except CatalogRateLimitedError as exc:
            errors.append(f"{candidate_url}: {exc}")
            retry_after_seconds = int(exc.retry_after_seconds)
            break
        except Exception as exc:
            errors.append(f"{candidate_url}: {str(exc)[:400]}")
    if not candidate_urls:
        errors.append("Aucune URL de collection ou de produit n’a été trouvée dans le sitemap de ce domaine.")
    status = "partial" if errors else "finished"
    if not candidates and errors:
        status = "partial"
    rate_limited_count = sum(1 for error in errors if "HTTP 429" in error or "limite temporairement" in error)
    return {"status": status, "query": value, "candidates": candidates, "candidate_count": len(candidates),
            "errors": errors[:10], "rate_limited_count": rate_limited_count,
            "rate_limited": rate_limited_count > 0, "retry_after_seconds": retry_after_seconds}


def _number(token: str) -> float:
    cleaned = re.sub(r"[^\d,.-]", "", token)
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    return float(cleaned)


def _extract_creg_month(pdf_path: Path, source_url: str, period: str) -> dict[str, Any]:
    with pdfplumber.open(pdf_path) as pdf:
        tables = [table for page in pdf.pages for table in (page.extract_tables() or [])]
    found: list[float] | None = None
    for table in tables:
        for row in table:
            cells = [str(cell or "") for cell in row]
            label = " ".join(cells).lower()
            if "prix moyen commercial de l'électricité" not in label or "€/an" not in label:
                continue
            values = []
            for cell in cells:
                for token in re.findall(r"\d{1,3}(?:[. ]\d{3})*(?:,\d{2})", cell):
                    try:
                        values.append(_number(token))
                    except ValueError:
                        pass
            annual_values = [value for value in values if value >= 100]
            if len(annual_values) >= 4:
                found = annual_values[-4:]
                break
        if found:
            break
    if not found or any(value < 100 or value > 10000 for value in found):
        raise ValueError("Ligne CREG ‘prix moyen commercial, €/an’ introuvable ou invalide.")
    rates = {region: round(found[index] / 3500, 5) for region, index in REGIONS.items()}
    return {"rates": rates, "period": period, "annual_bill_eur": dict(zip(REGIONS, found)), "source": source_url, "fetched_at": now_iso(), "status": "ok"}


def refresh_creg() -> dict[str, Any]:
    base = _clean_url(os.getenv("CREG_DASHBOARD_BASE", "https://www.creg.be/sites/default/files/assets/Prices/Dashboard/tableaudebord"))
    now = datetime.now(timezone.utc)
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    for offset in range(18):
        year, month = now.year, now.month - offset
        while month <= 0:
            year -= 1
            month += 12
        period = f"{year}{month:02d}"
        url = f"{base}{period}.pdf"
        response = _safe_get(session, url, timeout=35)
        if response.status_code == 404:
            continue
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            continue
        temporary = Path(os.getenv("DATA_DIR", "/data")) / "creg-latest.pdf"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(response.content)
        return _extract_creg_month(temporary, url, f"{year}-{month:02d}")
    raise ValueError("Aucun tableau de bord CREG mensuel n'a été trouvé sur les 18 derniers mois.")
