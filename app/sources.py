from __future__ import annotations

import logging
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import os
import re
import socket
import time
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import pdfplumber
import requests
from defusedxml import ElementTree as ET


UA = "RADIS-3D-Cost/0.1 (catalogue and public tariff refresh)"
REGIONS = {"Belgique": 0, "Flandre": 1, "Bruxelles": 2, "Wallonie": 3}
LOGGER = logging.getLogger(__name__)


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
    weight = variant.get("weight")
    unit = str(variant.get("weight_unit") or "g").lower()
    if weight is None and variant.get("grams"):
        return float(variant["grams"])
    if weight:
        return float(weight) * ({"kg": 1000, "g": 1, "lb": 453.592, "oz": 28.3495}.get(unit, 1))
    text = f"{variant.get('title', '')} {product.get('title', '')}"
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|g)\b", text, re.I)
    if match:
        value = float(match.group(1).replace(",", "."))
        return value * (1000 if match.group(2).lower() == "kg" else 1)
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
        self.visible_text: list[str] = []
        self._json_ld_depth = 0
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
        elif tag in {"script", "style", "noscript"}:
            self._hidden_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._json_ld_depth:
            self._json_ld_depth -= 1
        elif tag in {"script", "style", "noscript"} and self._hidden_depth:
            self._hidden_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._json_ld_depth and self.json_ld:
            self.json_ld[-1] += data
        elif not self._hidden_depth:
            clean = " ".join(data.split())
            if clean:
                self.visible_text.append(clean)


def _shopify_get(session: requests.Session, url: str, *, params: dict[str, Any] | None = None) -> requests.Response:
    response = _safe_get(session, url, params=params, timeout=35)
    if response.status_code == 429:
        retry_after = response.headers.get("Retry-After", "5")
        try:
            delay = float(retry_after)
        except ValueError:
            try:
                delay = (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                delay = 5
        time.sleep(max(1, min(delay, 90)))
        response = _safe_get(session, url, params=params, timeout=35)
    return response


def _products_from_shopify_pages(session: requests.Session, collection_url: str) -> list[dict[str, Any]]:
    """Use Shopify's bulk collection feed when available, then public product pages."""
    collection_path = re.sub(r"/products\.json/?$", "", urlsplit(collection_url).path)
    if not collection_path.endswith("/"):
        collection_path += "/"
    parts = urlsplit(collection_url)
    page_url = urlunsplit((parts.scheme, parts.netloc, collection_path, "", ""))
    store_root = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))

    # Shopify's public collection JSON can return up to 250 products per request.
    # Some stores disable or rate-limit it; fall back without waiting on a 429.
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
            response = _shopify_get(product_session, product_url)
            response.raise_for_status()
            product = response.json()
            product["_source_url"] = urljoin(store_root, f"{locale_prefix}products/{handle}")
            product["_prices_in_cents"] = True
            time.sleep(0.1)
            return product

    products: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as executor:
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
            if kind == "Product" or isinstance(kind, list) and "Product" in kind:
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


def _esun_weight(title: str, description: str = "", visible_text: str = "") -> float | None:
    patterns = [r"\b(\d+(?:[.,]\d+)?)\s*(kg|g)\b(?!\s*/)",
                r"(?:net\s+weight|weight|spool|filament)[^\d]{0,35}(\d+(?:[.,]\d+)?)\s*(kg|g)\b(?!\s*/)"]
    for source, pattern in ((title, patterns[0]), (description, patterns[1])):
        match = re.search(pattern, source, re.I)
        if match:
            value = float(match.group(1).replace(",", "."))
            return round(value * (1000 if match.group(2).lower() == "kg" else 1), 1)
    for fragment in re.findall(r"(?:net\s+weight|weight|spool|filament)[^.!?]{0,100}", visible_text, re.I):
        match = re.search(patterns[1], fragment, re.I)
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
    for page in range(1, 10):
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
    listing_has_prices = any(any(offer.get("price") is not None for offer in _json_ld_offers(product)) for product in product_data)
    listing_has_weights = any(_esun_weight(str(product.get("name") or ""), str(product.get("description") or "")) is not None for product in product_data)
    if not product_data or not listing_has_prices or not listing_has_weights:
        product_data = []
        for product_url in sorted(product_urls):
            response = _safe_get(session, product_url, timeout=35)
            response.raise_for_status()
            parsed = _EsunPageParser()
            parsed.feed(response.text)
            pages_by_url[product_url] = parsed
            detail_products = _json_ld_products(parsed.json_ld)
            if detail_products:
                product_data.extend(detail_products)
            else:
                price = parsed.meta.get("product:price:amount") or parsed.meta.get("og:price:amount") or parsed.meta.get("price")
                if price:
                    product_data.append({"name": parsed.meta.get("og:title", ""), "url": product_url,
                                         "sku": parsed.meta.get("sku", ""), "offers": [{"price": price,
                                         "priceCurrency": parsed.meta.get("product:price:currency") or parsed.meta.get("og:price:currency") or "EUR"}]})
            time.sleep(0.15)
    if not product_data:
        raise ValueError("eSUN répond, mais ne publie pas de données produit structurées lisibles par l’importeur.")

    records: list[dict[str, Any]] = []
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
            weight = _esun_weight(title, str(product.get("description") or ""), visible_text[:6000])
            if weight is None:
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
    if host in {"www.esun3dstoreeu.com", "esun3dstoreeu.com", "eu.esun3dstore.com", "eu.esun3d.com", "www.esun3d.com", "esun3d.com"}:
        return refresh_esun(url, source_name, source_id)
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
