"""Private network bridge for Brother QL label printers.

This service is separately licensed from RADIS and uses brother-ql-inventree
to encode the Brother raster protocol. Compose places it on a dedicated Docker
network shared with the app and worker, not with PostgreSQL or Redis. It is not
published on a host port; NAS firewall rules should restrict egress to configured
printer IPs on TCP 9100.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import ipaddress
import json
import os
import socket
import threading
from pathlib import Path
from typing import Any

import anyio
from fastapi import FastAPI, HTTPException, Request
from PIL import Image, UnidentifiedImageError

TOKEN_FILE = Path(os.environ.get("BROTHER_PRINT_TOKEN_FILE", "/data/.brother-print-token"))
ALLOWED_PRINTERS_FILE = Path(os.environ.get("BROTHER_PRINT_ALLOWED_IPS_FILE", "/printer-policy/allowed-ips.json"))
MAX_BODY_BYTES = 500_000
MAX_IMAGE_BYTES = 300_000
IMAGE_SIZES = {"d24": (236, 236), "17x54": (566, 165)}
PRINTER_MODELS = {"QL-810W", "QL-820NWB"}
PRIVATE_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
Image.MAX_IMAGE_PIXELS = 100_000

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
PRINT_LOCK = threading.Lock()


def authorize(request: Request) -> None:
    if TOKEN_FILE.is_symlink():
        raise HTTPException(status_code=503, detail="Le jeton du service d’impression n’est pas sûr.")
    try:
        token = TOKEN_FILE.read_text(encoding="ascii").strip()
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Le service d’impression n’est pas initialisé.") from exc
    supplied = request.headers.get("authorization", "")
    try:
        authorized = hmac.compare_digest(supplied.encode("ascii"), f"Bearer {token}".encode("ascii"))
    except UnicodeEncodeError:
        authorized = False
    if len(token) < 32 or not authorized:
        raise HTTPException(status_code=401, detail="Accès refusé.")


def validate_printer_ip(value: Any) -> str:
    try:
        address = ipaddress.ip_address(str(value))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="L’adresse de l’imprimante doit être une IPv4 privée.") from exc
    if address.version != 4 or not any(address in network for network in PRIVATE_NETWORKS):
        raise HTTPException(status_code=422, detail="L’imprimante doit être sur une adresse IPv4 privée.")
    return str(address)


def allowed_printer_ips() -> set[str]:
    if ALLOWED_PRINTERS_FILE.is_symlink():
        raise HTTPException(status_code=503, detail="La politique réseau du service d’impression n’est pas sûre.")
    try:
        configured = json.loads(ALLOWED_PRINTERS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail="La politique réseau du service d’impression n’est pas initialisée.") from exc
    if not isinstance(configured, list) or len(configured) > 4:
        raise HTTPException(status_code=503, detail="La politique réseau du service d’impression est invalide.")
    try:
        return {validate_printer_ip(address) for address in configured}
    except HTTPException as exc:
        raise HTTPException(status_code=503, detail="La politique réseau contient une adresse d’imprimante invalide.") from exc


def send_to_printer(payload: dict[str, Any]) -> None:
    from brother_ql.conversion import convert
    from brother_ql.raster import BrotherQLRaster

    model = payload.get("model")
    media = payload.get("media")
    if model not in PRINTER_MODELS or media not in IMAGE_SIZES:
        raise HTTPException(status_code=422, detail="Modèle ou format d’étiquette non pris en charge.")
    printer_ip = validate_printer_ip(payload.get("printer_ip"))
    if printer_ip not in allowed_printer_ips():
        raise HTTPException(status_code=403, detail="Cette imprimante ne figure pas dans la liste autorisée de RADIS.")
    encoded = payload.get("image_base64")
    if not isinstance(encoded, str) or len(encoded) > MAX_IMAGE_BYTES * 2:
        raise HTTPException(status_code=413, detail="Image d’étiquette trop volumineuse.")
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError, binascii.Error) as exc:
        raise HTTPException(status_code=422, detail="Image d’étiquette invalide.") from exc
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image d’étiquette trop volumineuse.")
    try:
        from io import BytesIO

        with Image.open(BytesIO(image_bytes)) as source:
            source.verify()
        with Image.open(BytesIO(image_bytes)) as source:
            if source.format != "PNG" or source.size != IMAGE_SIZES[media]:
                raise HTTPException(status_code=422, detail="Les dimensions de l’image ne correspondent pas au format d’étiquette.")
            image = source.convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise HTTPException(status_code=422, detail="Image PNG invalide.") from exc

    with PRINT_LOCK:
        qlr = BrotherQLRaster(model=model)
        instructions = convert(qlr, [image], label=media, cut=True, rotate="auto", hq=True, compress=False)
        try:
            with socket.create_connection((printer_ip, 9100), timeout=3) as connection:
                connection.settimeout(10)
                connection.sendall(instructions)
        except OSError as exc:
            raise HTTPException(status_code=502, detail="Connexion à l’imprimante impossible sur le port TCP 9100.") from exc


@app.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.post("/print")
async def print_label(request: Request) -> dict[str, Any]:
    authorize(request)
    try:
        content_length = int(request.headers.get("content-length", "0"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Taille de requête invalide.") from exc
    if content_length <= 0 or content_length > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Requête d’impression trop volumineuse.")
    try:
        payload = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Requête JSON invalide.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Requête d’impression invalide.")
    await anyio.to_thread.run_sync(send_to_printer, payload)
    return {"ok": True, "status": "sent"}
